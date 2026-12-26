"""Staff records application factory. See the workspace README for setup."""
import csv
import hashlib
import hmac
import io
import ipaddress
import json
import math
import os
import re
import secrets
import sqlite3
import sys
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from flask import (Flask, Request, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash
from db import close_db, get_db, init_db, now, references
from staff_repository import StaffConflict, StaffPolicy, StaffRepository
from staff_profile import (PROFILE_FIELDS, PROFILE_LABELS, PROFILE_SECTIONS, PROFILE_CHOICES,
    MULTILINE_FIELDS, DOCUMENT_KINDS, DOCUMENT_STATUSES, load_profile, load_documents,
    validate_profile, save_profile, completeness)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from template_core import WorkspaceProfile


def directory():
    return StaffRepository(get_db())


class MemoryUploadRequest(Request):
    """Keep bounded preview uploads out of temporary disk files."""
    def _get_file_stream(self,total_content_length,content_type,filename=None,content_length=None):
        return io.BytesIO()

def audit(action, staff_pk=None, changes=None):
    get_db().execute('INSERT INTO audit_events(staff_id,actor_id,action,changes_json,created_at) VALUES(?,?,?,?,?)',
                     (staff_pk, g.user['id'] if getattr(g,'user',None) else None,
                      action, json.dumps(changes or {}, ensure_ascii=False), now()))

def csrf_token():
    if 'csrf_token' not in session:
        session['csrf_token'] = secrets.token_urlsafe(32)
    return session['csrf_token']

def roles(*allowed):
    def decorator(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            if not g.user:
                return redirect(url_for('login'))
            if allowed and g.user['role'] not in allowed:
                abort(403)
            return fn(*args, **kwargs)
        return wrapped
    return decorator

def password_error(value):
    if not 12 <= len(value) <= 128 or not value.strip():
        return 'Use a password of 12 to 128 characters.'
    return None

def user_errors(form):
    errors = {}
    if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{2,49}', form.get('username','')):
        errors['username'] = 'Use 3 to 50 lowercase letters, numbers, dots, underscores or hyphens.'
    if not 1 <= len(form.get('display_name','')) <= 100:
        errors['display_name'] = 'Enter a display name of up to 100 characters.'
    error = password_error(form.get('password',''))
    if error: errors['password'] = error
    return errors

def validated_history(form):
    data = {key: form.get(key, '').strip() for key in ('change_type', 'effective_date', 'description')}
    errors = {}
    if data['change_type'] not in ('employment', 'status', 'department', 'position', 'note'):
        errors['change_type'] = 'Choose a valid entry type.'
    try:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', data['effective_date']):
            raise ValueError
        date.fromisoformat(data['effective_date'])
    except ValueError:
        errors['effective_date'] = 'Enter a valid date in YYYY-MM-DD format.'
    if not 1 <= len(data['description']) <= 2000:
        errors['description'] = 'Enter a description of 1 to 2000 characters.'
    elif not data['description'].replace('\r', '').replace('\n', '').replace('\t', '').isprintable():
        errors['description'] = 'Use printable text and line breaks.'
    return data, errors


def positive_int(value, default, maximum=100000):
    try: return min(max(1,int(value)),maximum)
    except (ValueError,TypeError): return default

def aggregates():
    conn = get_db()
    total = conn.execute('SELECT count(*) FROM staff').fetchone()[0]
    active = conn.execute("SELECT count(*) FROM staff s JOIN reference_values r ON r.id=s.status_id WHERE r.code='active'").fetchone()[0]
    departments = conn.execute('SELECT count(DISTINCT department_id) FROM staff').fetchone()[0]
    month = datetime.now(timezone.utc).strftime('%Y-%m')
    new = conn.execute('SELECT count(*) FROM staff WHERE substr(start_date,1,7)=?',(month,)).fetchone()[0]
    by_department = [dict(r) for r in conn.execute('SELECT r.label,count(s.id) AS count FROM reference_values r LEFT JOIN staff s ON s.department_id=r.id WHERE r.group_name=? GROUP BY r.id ORDER BY count DESC,r.label',('departments',))]
    by_status = [dict(r) for r in conn.execute('SELECT r.label,r.code,count(s.id) AS count FROM reference_values r LEFT JOIN staff s ON s.status_id=r.id WHERE r.group_name=? GROUP BY r.id ORDER BY count DESC,r.label',('statuses',))]
    return dict(total=total,active=active,departments=departments,new_this_month=new), by_department, by_status

def events(staff_pk=None, limit=100, offset=0):
    sql = 'SELECT a.*,u.display_name AS actor,s.full_name,s.staff_id AS staff_code FROM audit_events a LEFT JOIN users u ON u.id=a.actor_id LEFT JOIN staff s ON s.id=a.staff_id'
    args=[]
    if staff_pk:
        sql += ' WHERE a.staff_id=?'; args.append(staff_pk)
    sql += ' ORDER BY a.id DESC LIMIT ? OFFSET ?'; args.extend([limit,offset])
    result=[]
    for row in get_db().execute(sql,args):
        item=dict(row)
        changes=json.loads(item['changes_json'])
        item['details']=', '.join(changes.keys()) if changes else 'No field details'
        item['actor']=item['actor'] or 'System'
        result.append(item)
    return result

def create_app(config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.request_class=MemoryUploadRequest
    profile = (config or {}).get('PROFILE') or WorkspaceProfile.load()
    database = os.environ.get('STAFF_DATABASE', str(Path(app.instance_path)/'staff.sqlite3'))
    if database != ':memory:': database = str(Path(database).resolve())
    app.config.from_mapping(PROFILE=profile, DATABASE=database,SECRET_KEY=os.environ.get('STAFF_SECRET_KEY'),
        SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_NAME=os.environ.get('STAFF_SESSION_COOKIE_NAME','staff_session'),
        SESSION_COOKIE_SECURE=os.environ.get('STAFF_COOKIE_SECURE','0')=='1',
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),MAX_CONTENT_LENGTH=65536,
        CSRF_ENABLED=True,DEMO=os.environ.get('STAFF_DEMO','0')=='1',
        CONTRACT_WORKSPACE_URL=os.environ.get('STAFF_CONTRACT_WORKSPACE_URL', f'http://127.0.0.1:{profile.contracts_port}'),
        DOCUMENT_HOSTS=tuple(h.strip().lower() for h in os.environ.get(
            'STAFF_DOCUMENT_HOSTS','').split(',') if h.strip()))
    if config:
        app.config.update(config)
    app.jinja_env.globals['profile'] = profile
    if app.config['DATABASE'] != ':memory:':
        private_dir = Path(app.config['DATABASE']).resolve().parent
        private_dir.mkdir(parents=True, exist_ok=True)
    elif not app.config['SECRET_KEY']:
        app.config['SECRET_KEY'] = secrets.token_hex(32)
    # Local QA and operational databases must not accept each other's sessions,
    # even when hosted on the same computer and configured with the same key.
    app.config['SESSION_DATABASE_ID']=hashlib.sha256(
        (str(Path(app.config['DATABASE']).resolve()) if app.config['DATABASE']!=':memory:'
         else secrets.token_hex(32)).encode()).hexdigest()
    if not app.config['SECRET_KEY']:
        secret_path=private_dir/'session-secret'
        if not secret_path.exists():
            try:
                with secret_path.open('x',encoding='ascii') as handle: handle.write(secrets.token_hex(32))
                try: secret_path.chmod(0o600)
                except OSError: pass
            except FileExistsError: pass
        app.config['SECRET_KEY']=secret_path.read_text(encoding='ascii').strip()
    app.teardown_appcontext(close_db)
    app.jinja_env.globals['csrf_token']=csrf_token
    app.jinja_env.globals.update(profile_fields=PROFILE_FIELDS,profile_labels=PROFILE_LABELS,
        profile_sections=PROFILE_SECTIONS,profile_choices=PROFILE_CHOICES,multiline_fields=MULTILINE_FIELDS,
        document_kinds=DOCUMENT_KINDS,document_statuses=DOCUMENT_STATUSES)
    with app.app_context():
        init_db()
        if get_db().execute("SELECT 1 FROM audit_events WHERE action='demo_data_seeded' LIMIT 1").fetchone():
            app.config['DEMO']=True

    @app.before_request
    def authenticate():
        if request.endpoint in ('import_preview','bulk_import_preview','bulk_import_commit'):
            request.max_content_length=2*1024*1024+65536
        g.user=None
        if session.get('user_id') and session.get('database_id')==app.config['SESSION_DATABASE_ID']:
            row=get_db().execute('SELECT * FROM users WHERE id=? AND active=1',(session['user_id'],)).fetchone()
            if row and row['session_version']==session.get('session_version'):
                g.user=dict(row)
            else: session.clear()
        elif session.get('user_id'):
            session.clear()
        if request.url_rule is not None and request.method in ('POST','PUT','PATCH','DELETE') and app.config['CSRF_ENABLED']:
            supplied=request.form.get('csrf_token') or request.headers.get('X-CSRF-Token','')
            expected=session.get('csrf_token','')
            if not expected or not hmac.compare_digest(str(expected),str(supplied)):
                abort(400,description='Your form expired. Reload the page and try again.')
        if g.user and g.user['must_change_password'] and request.endpoint not in (
            'password_change','logout','static','health','theme') and not request.path.startswith('/api/'):
            return redirect(url_for('password_change'))

    @app.after_request
    def security_headers(response):
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['X-Frame-Options']='DENY'
        response.headers['Referrer-Policy']='same-origin'
        response.headers['Permissions-Policy']='camera=(), microphone=(), geolocation=()'
        response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
        if request.endpoint!='static': response.headers['Cache-Control']='no-store'
        if app.config['SESSION_COOKIE_SECURE']:
            response.headers['Strict-Transport-Security']='max-age=31536000'
        return response

    @app.context_processor
    def template_globals():
        def query_string(**overrides):
            args=request.args.to_dict(); args.update(overrides)
            return urlencode({k:v for k,v in args.items() if v is not None and v!=''})
        return dict(current_user=g.user,can_edit=bool(g.user and g.user['role'] in ('admin','hr')),
                    csrf_token=csrf_token,query_string=query_string,demo_mode=app.config['DEMO'])

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(409)
    @app.errorhandler(413)
    @app.errorhandler(429)
    def handle_error(error):
        if request.path.startswith('/api/'):
            return jsonify(error={'code':error.code,'message':error.description}),error.code
        return render_template('error.html',code=error.code,message=error.description),error.code

    @app.get('/theme.css')
    def theme():
        return Response(':root{--accent:' + profile.accent + '}', mimetype='text/css')

    @app.get('/health')
    def health(): return jsonify(status='ok',service='staff')

    @app.route('/setup',methods=['GET','POST'])
    def setup():
        if get_db().execute('SELECT 1 FROM users LIMIT 1').fetchone(): return redirect(url_for('login'))
        try: loopback=ipaddress.ip_address(request.remote_addr or '').is_loopback
        except ValueError: loopback=False
        if not loopback or urlsplit(request.host_url).hostname not in ('localhost','127.0.0.1','::1'):
            abort(403,description='Create the initial administrator from localhost or use the CLI.')
        form=request.form.to_dict(); errors={}
        if request.method=='POST':
            form['username']=form.get('username','').strip().lower()
            form['display_name']=form.get('display_name','').strip()
            errors=user_errors(form)
            if form.get('password')!=form.get('password_confirm'): errors['password_confirm']='Passwords must match.'
            if not errors:
                conn=get_db()
                try:
                    conn.execute('BEGIN IMMEDIATE')
                    if conn.execute('SELECT 1 FROM users LIMIT 1').fetchone():
                        conn.rollback(); return redirect(url_for('login'))
                    cur=conn.execute('INSERT INTO users(username,display_name,password_hash,role,created_at) VALUES(?,?,?,?,?)',
                        (form['username'],form['display_name'],generate_password_hash(form['password']),'admin',now()))
                    audit('administrator_initialized',changes={'username':form['username']})
                    conn.commit()
                    session.clear(); session.update(user_id=cur.lastrowid,session_version=1,
                                                    database_id=app.config['SESSION_DATABASE_ID'])
                    session.permanent=True
                    flash('Administrator created. Your workspace is ready.','success')
                    return redirect(url_for('dashboard'))
                except Exception:
                    conn.rollback(); raise
        return render_template('auth.html',mode='setup',form=form,errors=errors),400 if errors else 200

    @app.route('/login',methods=['GET','POST'])
    def login():
        if not get_db().execute('SELECT 1 FROM users LIMIT 1').fetchone(): return redirect(url_for('setup'))
        if g.user: return redirect(url_for('dashboard'))
        errors={}; form=request.form.to_dict()
        if request.method=='POST':
            username=form.get('username','').strip().lower()
            ip=request.remote_addr or 'unknown'; stamp=int(time.time()); conn=get_db()
            key=hashlib.sha256((ip+'\0'+username).encode()).hexdigest()
            ip_key=hashlib.sha256(ip.encode()).hexdigest()
            conn.execute('DELETE FROM login_attempts WHERE created_at<?',(stamp-900,)); conn.commit()
            pair=conn.execute('SELECT count(*) FROM login_attempts WHERE attempt_key=?',(key,)).fetchone()[0]
            total=conn.execute('SELECT count(*) FROM login_attempts WHERE ip_key=?',(ip_key,)).fetchone()[0]
            if pair>=5 or total>=30:
                abort(429,description='Too many sign-in attempts. Try again in 15 minutes.')
            row=conn.execute('SELECT * FROM users WHERE username=?',(username,)).fetchone()
            # A per-process dummy hash keeps unknown-account requests on the hash-verification path.
            check_hash=row['password_hash'] if row else app.config['DUMMY_PASSWORD_HASH']
            valid=check_password_hash(check_hash,form.get('password','')[:129])
            if row and row['active'] and valid:
                session.clear(); session.update(user_id=row['id'],session_version=row['session_version'],
                                                database_id=app.config['SESSION_DATABASE_ID'])
                session.permanent=True
                conn.execute('DELETE FROM login_attempts WHERE attempt_key=?',(key,)); conn.commit()
                return redirect(url_for('password_change' if row['must_change_password'] else 'dashboard'))
            conn.execute('INSERT INTO login_attempts(attempt_key,ip_key,created_at) VALUES(?,?,?)',(key,ip_key,stamp)); conn.commit()
            errors['password']='The username or password is incorrect.'
        return render_template('auth.html',mode='login',form=form,errors=errors),400 if errors else 200

    app.config['DUMMY_PASSWORD_HASH']=generate_password_hash(secrets.token_urlsafe(32))

    @app.post('/logout')
    def logout():
        session.clear(); return redirect(url_for('login'))

    @app.route('/account/password',methods=['GET','POST'])
    @roles('admin','hr','viewer')
    def password_change():
        errors={}; form=request.form.to_dict()
        if request.method=='POST':
            if not check_password_hash(g.user['password_hash'],form.get('old_password','')):
                errors['old_password']='The current password is incorrect.'
            error=password_error(form.get('password',''))
            if error: errors['password']=error
            if form.get('password')!=form.get('password_confirm'): errors['password_confirm']='Passwords must match.'
            if not errors:
                with get_db() as conn:
                    conn.execute('UPDATE users SET password_hash=?,session_version=session_version+1,must_change_password=0 WHERE id=?',
                                 (generate_password_hash(form['password']),g.user['id']))
                    audit('password_changed')
                user_id=g.user['id']; version=g.user['session_version']+1
                session.clear(); session.update(user_id=user_id,session_version=version,
                    database_id=app.config['SESSION_DATABASE_ID']); session.permanent=True
                flash('Password updated. Other sessions have been signed out.','success')
                return redirect(url_for('dashboard'))
        return render_template('auth.html',mode='password',form=form,errors=errors),400 if errors else 200

    @app.get('/')
    @roles('admin','hr','viewer')
    def dashboard():
        stats,by_department,by_status=aggregates()
        recent=directory().recent()
        return render_template('dashboard.html',stats=stats,by_department=by_department,by_status=by_status,recent=recent)

    @app.get('/staff')
    @roles('admin','hr','viewer')
    def staff_list():
        filters={k:request.args.get(k,'')[:150] for k in ('q','department','position','status','location')}
        records,total,page,pages = directory().page(
            filters, positive_int(request.args.get('page'), 1), public=g.user['role'] == 'viewer')
        return render_template('staff_list.html',staff=records,filters=filters,page=page,pages=pages,total=total,reference=references())

    def staff_form(current=None):
        errors={}; form=request.form.to_dict() if request.method=='POST' else dict(current or {})
        documents=load_documents(get_db(),current['id']) if current else load_documents(get_db(),'')
        if request.method=='POST':
            repository = directory()
            data,errors=repository.validate(form,current)
            details,new_documents,profile_errors=validate_profile(form,current,documents,app.config['DOCUMENT_HOSTS'])
            errors.update(profile_errors)
            for key,value in details.items(): form.setdefault(key,value)
            if not errors:
                conn=get_db(); stamp=now(); staff_pk=current['id'] if current else str(uuid.uuid4())
                try:
                    with conn:
                        if current:
                            try: version=int(form.get('version',''))
                            except ValueError: abort(409,description='Reload this record before saving your changes.')
                            changes = {k: {'changed': True} if k in ('email', 'phone') else
                                       {'before': current[k], 'after': data[k]}
                                       for k in StaffPolicy.fields if current[k] != data[k]}
                            changes.update({k:{'changed':True} for k in PROFILE_FIELDS if current.get(k,'')!=details[k]})
                            old_docs={d['kind']:d for d in documents}
                            for item in new_documents:
                                prior=old_docs[item['kind']]
                                if any(prior.get(key,'')!=item[key] for key in ('status','document_url')):
                                    changes['document_'+item['kind']]={'changed':True}
                            repository.update(staff_pk, data, stamp, g.user['id'], version)
                            audit('staff_updated',staff_pk,changes)
                        else:
                            repository.insert(staff_pk, data, stamp, g.user['id'])
                            audit('staff_created',staff_pk,{'fields':list(StaffPolicy.fields)})
                        save_profile(conn,staff_pk,details,new_documents,g.user['id'],stamp)
                    flash('Employee details saved.','success')
                    return redirect(url_for('staff_detail',staff_pk=staff_pk))
                except StaffConflict:
                    abort(409, description='This record changed while you were editing. Reload it and review the latest values.')
                except sqlite3.IntegrityError as exc:
                    if 'staff.staff_id_key' in str(exc): errors['staff_id']='This Staff ID already exists. Use a unique ID.'
                    else: errors['form']='Unable to save these values. Review the selected records.'
        supervisors=[dict(r) for r in get_db().execute('SELECT id,full_name,staff_id FROM staff ORDER BY full_name_key') if not current or r['id']!=current['id']]
        options=references()
        options['employment_types']=[r for r in options['employment_types'] if r['active'] and r['code'] in StaffPolicy.employment_types]
        legacy=bool(current and current.get('employment_type_id') and current.get('employment_type_code') not in StaffPolicy.employment_types)
        return render_template('staff_form.html',staff=current,form=form,errors=errors,reference=options,
            supervisors=supervisors,documents=documents,legacy_employment_type=legacy),400 if errors else 200

    @app.route('/staff/new',methods=['GET','POST'])
    @roles('admin','hr')
    def staff_new(): return staff_form()

    @app.route('/staff/<staff_pk>/edit',methods=['GET','POST'])
    @roles('admin','hr')
    def staff_edit(staff_pk):
        current=directory().get(staff_pk)
        if not current: abort(404)
        return staff_form(current)

    @app.get('/staff/<staff_pk>')
    @roles('admin','hr','viewer')
    def staff_detail(staff_pk):
        record=directory().get(staff_pk, public=g.user['role']=='viewer')
        if not record: abort(404)
        history=[dict(r) for r in get_db().execute('SELECT h.*,u.display_name AS actor FROM employment_history h LEFT JOIN users u ON u.id=h.created_by WHERE h.staff_id=? AND h.deleted_at IS NULL ORDER BY h.effective_date DESC,h.id DESC',(staff_pk,))]
        deleted_history = []
        if g.user['role'] in ('admin', 'hr'):
            deleted_history = [dict(r) for r in get_db().execute('''SELECT h.*,u.display_name AS actor,
                d.display_name AS deleted_actor FROM employment_history h
                LEFT JOIN users u ON u.id=h.created_by LEFT JOIN users d ON d.id=h.deleted_by
                WHERE h.staff_id=? AND h.deleted_at IS NOT NULL ORDER BY h.deleted_at DESC,h.id DESC''', (staff_pk,))]
        recent=events(staff_pk,20) if g.user['role']!='viewer' else []
        documents=load_documents(get_db(),staff_pk) if g.user['role']!='viewer' else []
        if g.user['role']=='viewer':
            history=[]
        return render_template('staff_detail.html',staff=record,history=history,deleted_history=deleted_history,recent_audit=recent,
                               reference=references(),documents=documents)

    @app.get('/staff/<staff_pk>/completeness')
    @roles('admin','hr')
    def staff_completeness(staff_pk):
        record=directory().get(staff_pk)
        if not record: abort(404)
        summary=completeness(record,load_profile(get_db(),staff_pk),load_documents(get_db(),staff_pk))
        return render_template('completeness.html',staff=record,summary=summary)

    @app.get('/reports/completeness')
    @roles('admin','hr')
    def completeness_report():
        records,total,page,pages=directory().page({},positive_int(request.args.get('page'),1))
        summaries=[]
        for record in records:
            counts=completeness(record,load_profile(get_db(),record['id']),load_documents(get_db(),record['id']))
            summaries.append(dict(id=record['id'],staff_id=record['staff_id'],full_name=record['full_name'],
                core_present=counts['core_required_present'],source_recorded=counts['source_recorded_count']))
        return render_template('completeness_report.html',records=summaries,total=total,page=page,pages=pages)

    from bulk_import import register_bulk_import
    register_bulk_import(app, roles, audit)

    @app.route('/admin/import-preview',methods=['GET','POST'])
    @roles('admin','hr')
    def import_preview():
        from masterlist import parse_masterlist,MasterlistError
        errors={}; preview=None
        if request.method=='POST':
            upload=request.files.get('file')
            if not upload or not upload.filename:
                errors['file']='Choose an XLSX or UTF-8 CSV file.'
            else:
                try: preview=parse_masterlist(upload.stream,filename=upload.filename)
                except MasterlistError as error: errors['file']=str(error)
        return render_template('import_preview.html',errors=errors,preview=preview),400 if errors else 200

    @app.get('/admin/import-template.csv')
    @roles('admin','hr')
    def masterlist_template():
        # Header-only extension of the preview template. Stable Staff ID is explicit.
        headers=['Staff ID','Name','Current Position','Current Level','Current Department','Joining Date',
            'On-Going Contract Start','On-Going Contract End','DOB','Contact Personal Email','Contact Work Email',
            'Contact Phone Number','Contact Whatsapp','Contact Emergency','ID Card','Family Card',
            'Tax ID','Gender','Insurance Health','Insurance Employment','Personnel Detail Data','Code of Conduct',
            'Signed Contract','Prev. Position','Experience Assign.','Current Address']
        output=io.StringIO(newline='');csv.writer(output).writerow(headers)
        return Response('\ufeff'+output.getvalue(),mimetype='text/csv',
            headers={'Content-Disposition':'attachment; filename=masterlist-preview-template.csv'})

    @app.post('/staff/<staff_pk>/history')
    @roles('admin','hr')
    def staff_history(staff_pk):
        if not directory().get(staff_pk): abort(404)
        kind=request.form.get('change_type',''); effective=request.form.get('effective_date','')
        description=request.form.get('description','').strip()
        try:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',effective): raise ValueError
            date.fromisoformat(effective)
        except ValueError: abort(400,description='Enter a valid effective date.')
        if kind not in ('employment','status','department','position','note') or not 1<=len(description)<=2000:
            abort(400,description='Choose a change type and enter a description of up to 2000 characters.')
        with get_db() as conn:
            conn.execute('INSERT INTO employment_history(staff_id,change_type,effective_date,description,created_at,created_by) VALUES(?,?,?,?,?,?)',
                         (staff_pk,kind,effective,description,now(),g.user['id']))
            audit('employment_history_added',staff_pk,{'change_type':kind,'effective_date':effective})
        flash('Employment history added.','success')
        return redirect(url_for('staff_detail',staff_pk=staff_pk))

    def history_action_token(entry, action):
        payload = dict(purpose='employment_history_' + action, id=entry['id'], staff_id=entry['staff_id'],
                       change_type=entry['change_type'], effective_date=entry['effective_date'],
                       created_at=entry['created_at'], created_by=entry['created_by'], version=entry['version'],
                       deleted_at=entry['deleted_at'], deleted_by=entry['deleted_by'],
                       description=entry['description'], user_id=g.user['id'],
                       database_id=app.config['SESSION_DATABASE_ID'], csrf=csrf_token())
        key = app.secret_key.encode('utf-8') if isinstance(app.secret_key, str) else app.secret_key
        return hmac.new(key, json.dumps(payload, sort_keys=True, ensure_ascii=False).encode('utf-8'), hashlib.sha256).hexdigest()

    def history_edit_token(entry):
        return history_action_token(entry, 'edit')

    @app.route('/staff/<staff_pk>/history/<int:history_id>/edit', methods=['GET', 'POST'])
    @roles('admin', 'hr')
    def staff_history_edit(staff_pk, history_id):
        record = directory().get(staff_pk)
        if not record:
            abort(404)
        conn = get_db()

        def entry_record():
            row = conn.execute('''SELECT h.*,u.display_name AS actor FROM employment_history h
                LEFT JOIN users u ON u.id=h.created_by WHERE h.id=? AND h.staff_id=? AND h.deleted_at IS NULL''',
                (history_id, staff_pk)).fetchone()
            if not row:
                abort(404)
            return dict(row)

        entry = entry_record()
        form = {key: entry[key] for key in ('change_type', 'effective_date', 'description')}
        errors = {}
        token = history_edit_token(entry)
        status_code = 200
        if request.method == 'POST':
            form, errors = validated_history(request.form)
            supplied = request.form.get('edit_token', '')
            if not re.fullmatch(r'[0-9a-f]{64}', supplied) or not hmac.compare_digest(supplied, token):
                errors['_form'] = 'This entry changed or the edit form expired. Reload the latest entry before saving.'
                token = ''
                status_code = 409
            elif errors:
                status_code = 400
            else:
                try:
                    conn.execute('BEGIN IMMEDIATE')
                    entry = entry_record()
                    if not hmac.compare_digest(supplied, history_edit_token(entry)):
                        conn.rollback()
                        errors['_form'] = 'This entry changed while you were editing. Reload the latest entry before saving.'
                        token = ''
                        status_code = 409
                    else:
                        changed = [key for key in form if form[key] != entry[key]]
                        if changed:
                            conn.execute('''UPDATE employment_history SET change_type=?,effective_date=?,description=?,version=version+1
                                WHERE id=? AND staff_id=?''',
                                (form['change_type'], form['effective_date'], form['description'], history_id, staff_pk))
                            changes = {'history_id': history_id, 'fields': changed}
                            for field in changed:
                                changes[field] = ({'changed': True} if field == 'description' else
                                                  {'before': entry[field], 'after': form[field]})
                            audit('employment_history_updated', staff_pk, changes)
                        conn.commit()
                        flash('Employment history updated.' if changed else 'No history changes to save.', 'success')
                        return redirect(url_for('staff_detail', staff_pk=staff_pk) + '#employment-history')
                except sqlite3.Error:
                    conn.rollback()
                    errors['_form'] = 'The entry could not be saved. Reload the latest entry and try again.'
                    token = ''
                    status_code = 409
                except Exception:
                    conn.rollback()
                    raise
        return render_template('history_edit.html', staff=record, history_entry=entry,
                               form=form, errors=errors, edit_token=token), status_code

    def change_history_visibility(staff_pk, history_id, restoring=False):
        record = directory().get(staff_pk)
        if not record:
            abort(404)
        conn = get_db()
        action = 'restore' if restoring else 'delete'

        def entry_record():
            condition = 'IS NOT NULL' if restoring else 'IS NULL'
            row = conn.execute('''SELECT h.*,u.display_name AS actor,d.display_name AS deleted_actor
                FROM employment_history h LEFT JOIN users u ON u.id=h.created_by
                LEFT JOIN users d ON d.id=h.deleted_by WHERE h.id=? AND h.staff_id=? AND h.deleted_at ''' + condition,
                (history_id, staff_pk)).fetchone()
            if row is None:
                abort(404)
            return dict(row)

        entry = entry_record()
        errors, status_code = {}, 200
        token = history_action_token(entry, action)
        if request.method == 'POST':
            try:
                conn.execute('BEGIN IMMEDIATE')
                entry = entry_record()
                supplied = request.form.get('action_token', '')
                if not re.fullmatch(r'[0-9a-f]{64}', supplied) or not hmac.compare_digest(supplied, history_action_token(entry, action)):
                    conn.rollback()
                    errors['_form'] = 'This entry changed or the form expired. Reload the latest entry before continuing.'
                    token, status_code = '', 409
                else:
                    stamp = None if restoring else now()
                    actor = None if restoring else g.user['id']
                    conn.execute('UPDATE employment_history SET deleted_at=?,deleted_by=?,version=version+1 WHERE id=? AND staff_id=?',
                                 (stamp, actor, history_id, staff_pk))
                    audit('employment_history_restored' if restoring else 'employment_history_deleted', staff_pk,
                          {'history_id': history_id, 'change_type': entry['change_type'],
                           'effective_date': entry['effective_date'], 'version': entry['version'] + 1})
                    conn.commit()
                    flash('Employment history restored.' if restoring else 'Employment history moved to deleted entries.', 'success')
                    return redirect(url_for('staff_detail', staff_pk=staff_pk) + '#employment-history')
            except sqlite3.Error:
                conn.rollback()
                errors['_form'] = 'The history entry could not be changed. Reload the latest entry and try again.'
                token, status_code = '', 409
            except Exception:
                conn.rollback()
                raise
        return render_template('history_restore.html' if restoring else 'history_delete.html',
                               staff=record, history_entry=entry, errors=errors, action_token=token), status_code

    @app.route('/staff/<staff_pk>/history/<int:history_id>/delete', methods=['GET', 'POST'])
    @roles('admin', 'hr')
    def staff_history_delete(staff_pk, history_id):
        return change_history_visibility(staff_pk, history_id)

    @app.route('/staff/<staff_pk>/history/<int:history_id>/restore', methods=['GET', 'POST'])
    @roles('admin', 'hr')
    def staff_history_restore(staff_pk, history_id):
        return change_history_visibility(staff_pk, history_id, restoring=True)

    @app.get('/reports')
    @roles('admin','hr')
    def reports():
        stats,by_department,by_status=aggregates()
        return render_template('reports.html',stats=stats,by_department=by_department,by_status=by_status)

    @app.get('/staff/export.csv')
    @roles('admin','hr')
    def export_csv():
        rows = directory().export_rows(request.args)
        output=io.StringIO(newline=''); writer=csv.writer(output)
        fields=('staff_id','full_name','department','position','location','employment_type','status','start_date','email','phone')
        writer.writerow(fields)
        def safe_cell(value):
            value='' if value is None else str(value)
            # Defend spreadsheet applications against formulas and control-prefix bypasses.
            if value.lstrip(' \t\r\n').startswith(('=','+','-','@')) or value.startswith(('\t','\r','\n')): value="'"+value
            return value
        for row in rows: writer.writerow([safe_cell(row[f]) for f in fields])
        with get_db(): audit('staff_exported',changes={'record_count':len(rows)})
        return Response('\ufeff'+output.getvalue(),mimetype='text/csv',headers={'Content-Disposition':'attachment; filename=staff.csv'})

    @app.route('/admin/users',methods=['GET','POST'])
    @roles('admin')
    def users_admin():
        errors={}; form=request.form.to_dict()
        if request.method=='POST':
            form['username']=form.get('username','').strip().lower(); form['display_name']=form.get('display_name','').strip()
            errors=user_errors(form)
            if form.get('role') not in ('admin','hr','viewer'): errors['role']='Select a valid role.'
            if not errors:
                try:
                    with get_db() as conn:
                        conn.execute('INSERT INTO users(username,display_name,password_hash,role,must_change_password,created_at) VALUES(?,?,?,?,1,?)',
                                     (form['username'],form['display_name'],generate_password_hash(form['password']),form['role'],now()))
                        audit('user_created',changes={'username':form['username'],'role':form['role']})
                    flash('Account created. The user must change their initial password.','success')
                    return redirect(url_for('users_admin'))
                except sqlite3.IntegrityError: errors['username']='This username is already in use.'
        users=[dict(r) for r in get_db().execute('SELECT id,username,display_name,role,active,must_change_password,created_at FROM users ORDER BY username')]
        return render_template('users.html',users=users,form=form,errors=errors),400 if errors else 200

    @app.post('/admin/users/<int:user_id>/status')
    @roles('admin')
    def user_status(user_id):
        active=request.form.get('active')
        if active not in ('0','1'): abort(400)
        conn=get_db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            row=conn.execute('SELECT * FROM users WHERE id=?',(user_id,)).fetchone()
            if not row: abort(404)
            if active=='0' and user_id==g.user['id']: abort(400,description='You cannot deactivate your own administrator account.')
            if active=='0' and row['role']=='admin' and conn.execute("SELECT count(*) FROM users WHERE role='admin' AND active=1").fetchone()[0]<=1:
                abort(400,description='At least one active administrator is required.')
            conn.execute('UPDATE users SET active=?,session_version=session_version+1 WHERE id=?',(int(active),user_id))
            if active=='0': conn.execute('UPDATE api_tokens SET revoked_at=? WHERE created_by=? AND revoked_at IS NULL',(now(),user_id))
            audit('user_access_changed',changes={'username':row['username'],'active':int(active)})
        flash('Account access updated.','success'); return redirect(url_for('users_admin'))

    @app.post('/admin/users/<int:user_id>/password')
    @roles('admin')
    def user_reset(user_id):
        password=request.form.get('password',''); error=password_error(password)
        if error: abort(400,description=error)
        if not get_db().execute('SELECT 1 FROM users WHERE id=?',(user_id,)).fetchone(): abort(404)
        with get_db() as conn:
            conn.execute('UPDATE users SET password_hash=?,session_version=session_version+1,must_change_password=1 WHERE id=?',
                         (generate_password_hash(password),user_id))
            conn.execute('UPDATE api_tokens SET revoked_at=? WHERE created_by=? AND revoked_at IS NULL',(now(),user_id))
            audit('user_password_reset',changes={'user_id':user_id})
        flash('Password reset. All sessions and integration tokens for this account were revoked.','success')
        return redirect(url_for('users_admin'))

    from reference_admin import register_reference_admin
    register_reference_admin(app, roles, audit, csrf_token)

    @app.route('/admin/integrations',methods=['GET','POST'])
    @roles('admin')
    def integrations_admin():
        errors={}; new_token=None
        if request.method=='POST':
            name=request.form.get('name','').strip()
            try: days=int(request.form.get('expires_in_days','90'))
            except ValueError: days=0
            if not 1<=len(name)<=100: errors['name']='Enter a token name of up to 100 characters.'
            if not 1<=days<=365: errors['expires_in_days']='Choose an expiry of 1 to 365 days.'
            if not errors:
                new_token='staff_'+secrets.token_urlsafe(32)
                expiry=(datetime.now(timezone.utc)+timedelta(days=days)).isoformat(timespec='seconds').replace('+00:00','Z')
                with get_db() as conn:
                    conn.execute('INSERT INTO api_tokens(name,token_hash,created_by,created_at,expires_at) VALUES(?,?,?,?,?)',
                        (name,hashlib.sha256(new_token.encode()).hexdigest(),g.user['id'],now(),expiry))
                    audit('integration_token_created',changes={'name':name,'expires_at':expiry})
        tokens=[dict(r) for r in get_db().execute('SELECT id,name,created_at,expires_at,revoked_at FROM api_tokens ORDER BY id DESC')]
        return render_template('integrations.html',tokens=tokens,new_token=new_token,errors=errors),400 if errors else 200

    @app.post('/admin/integrations/<int:token_id>/revoke')
    @roles('admin')
    def token_revoke(token_id):
        with get_db() as conn:
            row=conn.execute('SELECT * FROM api_tokens WHERE id=?',(token_id,)).fetchone()
            if not row: abort(404)
            conn.execute('UPDATE api_tokens SET revoked_at=? WHERE id=?',(now(),token_id))
            audit('integration_token_revoked',changes={'token_id':token_id})
        flash('Integration token revoked.','success'); return redirect(url_for('integrations_admin'))

    @app.get('/admin/audit')
    @roles('admin')
    def audit_log():
        total=get_db().execute('SELECT count(*) FROM audit_events').fetchone()[0]
        pages=max(1,math.ceil(total/50)); page=min(positive_int(request.args.get('page'),1),pages)
        return render_template('audit.html',events=events(limit=50,offset=(page-1)*50),page=page,pages=pages)

    def authorized_api():
        auth=request.headers.get('Authorization','')
        if not auth.startswith('Bearer ') or len(auth)>200: return False
        digest=hashlib.sha256(auth[7:].encode()).hexdigest()
        return bool(get_db().execute('SELECT 1 FROM api_tokens t JOIN users u ON u.id=t.created_by WHERE t.token_hash=? AND t.revoked_at IS NULL AND t.expires_at>? AND u.active=1 AND u.role=? AND u.must_change_password=0',
                                    (digest,now(),'admin')).fetchone())

    @app.get('/api/v1/staff')
    def api_staff_list():
        if not authorized_api(): return jsonify(error={'code':401,'message':'A valid staff-read bearer token is required.'}),401
        per_page=positive_int(request.args.get('per_page'),25,100)
        records,total,page,pages = directory().page(
            request.args, positive_int(request.args.get('page'),1), per_page, public=True)
        return jsonify(data=records, pagination=dict(page=page,per_page=per_page,total=total,pages=pages))

    @app.get('/api/v1/staff/<staff_pk>')
    def api_staff_detail(staff_pk):
        if not authorized_api(): return jsonify(error={'code':401,'message':'A valid staff-read bearer token is required.'}),401
        record=directory().get(staff_pk, public=True)
        if not record: abort(404)
        return jsonify(data=record)

    return app
