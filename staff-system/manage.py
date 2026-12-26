"""Local administration. Passwords are read interactively, never as CLI arguments."""
import argparse
import getpass
import json
import os
import secrets
import sqlite3
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path

from app import create_app, user_errors
from db import get_db, init_db, now, normalized, GROUPS
from werkzeug.security import generate_password_hash

ROOT=Path(__file__).resolve().parent

def inspect_backup(path):
    path=Path(path).resolve()
    if not path.is_file(): raise ValueError('Backup file does not exist.')
    conn=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
    try:
        if conn.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise ValueError('Backup integrity check failed.')
        if conn.execute('PRAGMA foreign_key_check').fetchall(): raise ValueError('Backup has invalid references.')
        version=conn.execute('PRAGMA user_version').fetchone()[0]
        if version not in (1,2,3,4): raise ValueError('Unsupported backup schema version.')
        tables={row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        expected={'users','staff','reference_values','employment_history','audit_events','api_tokens','login_attempts'}
        if version>=2: expected.update({'staff_details','staff_documents'})
        if version>=4 and not {'deleted_at','deleted_by','version'} <= {row[1] for row in conn.execute('PRAGMA table_info(employment_history)')}:
            raise ValueError('The backup is missing history recovery fields.')
        if not expected<=tables: raise ValueError('This is not a staff workspace backup.')
    finally: conn.close()
    return path

def backup_database(database,output):
    output=Path(output).resolve()
    if output.exists(): raise ValueError('Backup destination already exists. Choose a new filename.')
    output.parent.mkdir(parents=True,exist_ok=True)
    src=sqlite3.connect(str(database)); dest=sqlite3.connect(str(output))
    try: src.backup(dest)
    finally: dest.close(); src.close()
    try: output.chmod(0o600)
    except OSError: pass
    inspect_backup(output)
    return output

def seed_demo(conn):
    if conn.execute('SELECT count(*) FROM staff').fetchone()[0]:
        raise ValueError('Demo seed requires an empty staff table. Existing data was left unchanged.')
    # Follow each instance's current references, including edited labels and codes.
    groups = {group: [] for group in GROUPS}
    for row in conn.execute('SELECT id,group_name FROM reference_values WHERE active=1 ORDER BY id'):
        groups[row['group_name']].append(row['id'])
    if not all(groups.values()):
        raise ValueError('Activate at least one reference in each group before creating demo records.')

    def pick(group, index):
        ids = groups[group]
        return ids[index % len(ids)]

    count = 16
    stamp = now()
    with conn:
        for i in range(count):
            staff_pk = str(uuid.uuid4())
            staff_id = f'DEMO-{i + 1:03}'
            full_name = f'Sample Employee {i + 1:02} (Demo)'
            conn.execute('''INSERT INTO staff(id,staff_id,staff_id_key,full_name,full_name_key,email,phone,
              department_id,position_id,location_id,employment_type_id,status_id,start_date,created_at,updated_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
              (staff_pk,staff_id,normalized(staff_id),full_name,normalized(full_name),f'demo{i+1}@example.test','',
               pick('departments', i), pick('positions', i), pick('locations', i),
               pick('employment_types', i), pick('statuses', i),
               (date.today()-timedelta(days=(i*37)+5)).isoformat(),stamp,stamp))
        conn.execute('INSERT INTO audit_events(action,changes_json,created_at) VALUES(?,?,?)',
                     ('demo_data_seeded',json.dumps({'record_count':count,'synthetic':True}),stamp))
    return count

def main(argv=None):
    parser=argparse.ArgumentParser(description='Staff module administration')
    commands=parser.add_subparsers(dest='command',required=True)
    commands.add_parser('init',help='Create missing tables and reference options without deleting data')
    seed=commands.add_parser('seed-demo',help='Insert fictional staff into an empty database')
    seed.add_argument('--confirm-demo',action='store_true',help='Confirm that this is a demonstration database')
    create=commands.add_parser('create-user',help='Create an account using an interactive password prompt')
    create.add_argument('--username',required=True); create.add_argument('--display-name',required=True)
    create.add_argument('--role',choices=['admin','hr','viewer'],default='admin')
    run=commands.add_parser('run',help='Serve locally with Waitress')
    run.add_argument('--host',default=os.environ.get('STAFF_HOST','127.0.0.1'))
    run.add_argument('--port',type=int,default=os.environ.get('STAFF_PORT'))
    backup=commands.add_parser('backup',help='Create a consistent SQLite backup; may run while serving')
    backup.add_argument('--output',required=True)
    restore=commands.add_parser('restore',help='Restore an approved backup after stopping the service')
    restore.add_argument('--source',required=True); restore.add_argument('--confirm',action='store_true')
    commands.add_parser('check',help='Check database integrity and foreign keys')
    preview=commands.add_parser('preview-masterlist',help='Inspect an XLSX/CSV without importing employee records')
    preview.add_argument('--source',required=True);preview.add_argument('--output')
    args=parser.parse_args(argv)
    try:
        if args.command=='preview-masterlist':
            from masterlist import parse_masterlist
            report=parse_masterlist(args.source)
            text=json.dumps(report,ensure_ascii=False,indent=2)+'\n'
            if args.output:
                output=Path(args.output).resolve()
                if output==Path(args.source).resolve() or output.suffix.lower()!='.json':
                    raise ValueError('Choose a separate JSON output file, not the source workbook.')
                output.parent.mkdir(parents=True,exist_ok=True);output.write_text(text,encoding='utf-8')
                print('Preview report created:',output)
            else: print(text)
            return 0
        # Validate the proposed source before initializing or touching the destination database.
        source=None
        if args.command=='restore':
            if not args.confirm: raise ValueError('Restore requires --confirm and a stopped service.')
            source=inspect_backup(args.source)
        app=create_app()
        database=Path(app.config['DATABASE']).resolve()
        lock=Path(str(database)+'.running')
        if args.command=='run':
            if args.port is None:
                args.port = app.config['PROFILE'].staff_port
            if args.host not in ('127.0.0.1','::1','localhost') and not app.config['SESSION_COOKIE_SECURE']:
                raise ValueError('Non-loopback hosting requires STAFF_COOKIE_SECURE=1 and an approved HTTPS reverse proxy.')
            try:
                with lock.open('x',encoding='ascii') as handle: handle.write(str(os.getpid()))
            except FileExistsError:
                raise ValueError(f'Service lock exists: {lock}. Stop the owner process before removing a stale lock.')
            try:
                from waitress import serve
                print(f'Staff ready at http://{args.host}:{args.port}',flush=True)
                serve(app,host=args.host,port=args.port,threads=4,clear_untrusted_proxy_headers=True,
                      max_request_body_size=2*1024*1024+65536,inbuf_overflow=3*1024*1024)
            finally: lock.unlink(missing_ok=True)
            return 0
        with app.app_context():
            conn=get_db()
            if args.command=='init': print('Initialized:',database)
            elif args.command=='seed-demo':
                if not args.confirm_demo: raise ValueError('Use --confirm-demo only for a demonstration database.')
                print(f'Created {seed_demo(conn)} fictional records. A demo banner will appear on restart.')
            elif args.command=='create-user':
                password=getpass.getpass('Password (12 to 128 characters): ')
                confirmation=getpass.getpass('Confirm password: ')
                form=dict(username=args.username.strip().lower(),display_name=args.display_name.strip(),password=password)
                errors=user_errors(form)
                if password!=confirmation: errors['password_confirm']='Passwords must match.'
                if errors: raise ValueError('; '.join(errors.values()))
                first=not conn.execute('SELECT 1 FROM users LIMIT 1').fetchone()
                if first and args.role!='admin': raise ValueError('The first account must be an administrator.')
                with conn:
                    conn.execute('INSERT INTO users(username,display_name,password_hash,role,must_change_password,created_at) VALUES(?,?,?,?,?,?)',
                                 (form['username'],form['display_name'],generate_password_hash(password),args.role,0 if first else 1,now()))
                    conn.execute('INSERT INTO audit_events(action,changes_json,created_at) VALUES(?,?,?)',
                                 ('cli_user_created',json.dumps({'username':form['username'],'role':args.role}),now()))
                print('Created account:',form['username'])
            elif args.command=='backup': print('Backup created:',backup_database(database,args.output))
            elif args.command=='check':
                inspect_backup(database); print('Database integrity and references: OK')
            elif args.command=='restore':
                if lock.exists(): raise ValueError('Stop the service before restoring. A service lock is present.')
                if source==database: raise ValueError('The source backup and live database must be different files.')
                backup_name=database.parent/('before-restore-'+uuid.uuid4().hex+'.sqlite3')
                saved=backup_database(database,backup_name)
                src=sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)
                try: src.backup(conn)
                finally: src.close()
                # A v1 snapshot is upgraded additively before use by this application.
                init_db()
                # A historical snapshot must not silently resurrect sessions or API credentials.
                with conn:
                    for user in conn.execute('SELECT id FROM users').fetchall():
                        conn.execute('UPDATE users SET session_version=? WHERE id=?',
                                     (secrets.randbits(62)+1,user['id']))
                    conn.execute('UPDATE api_tokens SET revoked_at=? WHERE revoked_at IS NULL',(now(),))
                    conn.execute('INSERT INTO audit_events(action,changes_json,created_at) VALUES(?,?,?)',
                                 ('database_restored',json.dumps({'sessions_invalidated':True,'tokens_revoked':True}),now()))
                inspect_backup(database)
                print('Restored database:',database)
                print('Pre-restore backup:',saved)
                print('All sessions and integration tokens invalidated. Reissue approved tokens.')
    except (ValueError,sqlite3.Error,OSError) as error:
        print('Error:',error,file=sys.stderr); return 1
    return 0

if __name__=='__main__':
    raise SystemExit(main())
