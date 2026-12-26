"""Bounded, explicitly confirmed bulk creation. Uploads are never saved."""
import csv
import hashlib
import io
import json
from pathlib import Path
import secrets
import sqlite3
import uuid
from datetime import date, datetime

from flask import Response, current_app, g, jsonify, render_template, request, session, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer
from openpyxl import load_workbook

from db import get_db, normalized, now, references
from masterlist import MasterlistError, _read_source, _check_archive, _formula, _header_key
from staff_profile import PROFILE_LABELS, validate_profile, save_profile
from staff_repository import StaffPolicy, StaffRepository

MAX_EMPLOYEES = 500
MAX_ISSUES = 200
MAX_PHYSICAL_ROWS = 5001
MAX_COLUMNS = 64
MAX_CELL_CHARACTERS = 3000
HEADERS = {
    'staff_id': 'Staff ID', 'full_name': 'Full name',
    'department_id': 'Department', 'position_id': 'Position',
    'status_id': 'Staff status', 'start_date': 'Employment start date',
    'email': 'Email address', 'phone': 'Phone number', 'location_id': 'Work location',
    'employment_type_id': 'Employment type', 'supervisor_staff_id': 'Supervisor Staff ID',
    **PROFILE_LABELS,
}
REQUIRED_HEADERS = StaffPolicy.required
LOOKUPS = StaffPolicy.lookups
ALIASES = {_header_key(label): field for field, label in HEADERS.items()}
ALIASES.update({_header_key(field): field for field in HEADERS})
ALIASES.update({_header_key(label): field for label, field in (
    ('Name', 'full_name'), ('Status', 'status_id'), ('Joining date', 'start_date'),
    ('Start date', 'start_date'), ('Location', 'location_id'), ('Email', 'email'),
    ('Phone', 'phone'), ('Supervisor', 'supervisor_staff_id'), ('DOB', 'date_of_birth'),
    ('Current address', 'current_address'), ('WhatsApp', 'whatsapp'))})


def _filled(value):
    return value is not None and (not isinstance(value, str) or
                                 len(value) > MAX_CELL_CHARACTERS or bool(value.strip()))


def _unsafe_cell(value, data_type=None):
    # Bound work before lstrip/normalization: an XLSX shared string may occur
    # hundreds of times without increasing the source ZIP size appreciably.
    return (data_type in ('f', 'e') or
            (isinstance(value, str) and len(value) > MAX_CELL_CHARACTERS) or _formula(value))


def _rows(raw, extension):
    """Return bounded cells and formula positions, without evaluating formulas."""
    if extension == '.csv':
        try:
            reader = csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
            result = []
            for index, row in enumerate(reader, 1):
                if index > MAX_PHYSICAL_ROWS or len(row) > MAX_COLUMNS:
                    raise MasterlistError('LIMIT', 'Use at most 500 employee rows and 64 columns.')
                result.append((row, {i for i, value in enumerate(row) if _unsafe_cell(value)}))
            return result
        except (UnicodeError, csv.Error):
            raise MasterlistError('INVALID_CSV', 'Use a valid UTF-8 CSV file.') from None
    _check_archive(raw)
    workbook = None
    try:
        workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        if len(workbook.worksheets) != 1 or workbook.worksheets[0].sheet_state != 'visible':
            raise MasterlistError('SHEET', 'Use a single visible worksheet with column headings in row 1.')
        sheet = workbook.worksheets[0]
        if (sheet.max_row or 0) > MAX_PHYSICAL_ROWS or (sheet.max_column or 0) > MAX_COLUMNS:
            raise MasterlistError('LIMIT', 'Use at most 500 employee rows and 64 columns.')
        result = []
        for cells in sheet.iter_rows():
            if len(result) >= MAX_PHYSICAL_ROWS or len(cells) > MAX_COLUMNS:
                raise MasterlistError('LIMIT', 'Use at most 500 employee rows and 64 columns.')
            result.append(([cell.value for cell in cells],
                           {i for i, cell in enumerate(cells) if _unsafe_cell(cell.value, cell.data_type)}))
        return result
    except MasterlistError:
        raise
    except Exception:
        raise MasterlistError('INVALID_XLSX', 'The workbook could not be read. Use the flat import template.') from None
    finally:
        if workbook is not None:
            workbook.close()


def build_plan(raw, extension):
    rows = _rows(raw, extension)
    issues, issue_count, row_count = [], 0, 0

    def issue(row, field, message):
        nonlocal issue_count
        issue_count += 1
        if len(issues) < MAX_ISSUES:
            issues.append(dict(row=row, field=HEADERS.get(field, 'Column heading'), message=message))

    if not rows:
        issue(1, '', 'The file has no column headings.')
        return [], dict(ok=False, row_count=0, issue_count=issue_count, issues=issues)
    headers, header_formulas = rows[0]
    while headers and not _filled(headers[-1]):
        headers.pop()
    fields = []
    for index, value in enumerate(headers):
        field = ALIASES.get(_header_key(value)) if isinstance(value, str) and len(value) <= 200 else None
        if index in header_formulas:
            issue(1, '', 'Formulas are not accepted in column headings.')
        elif field is None:
            issue(1, '', 'An unrecognized column heading is present. Use the downloaded import template.')
        elif field in fields:
            issue(1, field, 'This column appears more than once.')
        fields.append(field)
    for field in REQUIRED_HEADERS:
        if field not in fields:
            issue(1, field, 'This required column is missing.')
    if issue_count:
        return [], dict(ok=False, row_count=0, issue_count=issue_count, issues=issues)
    conn = get_db()
    repository = StaffRepository(conn)
    existing = {row['staff_id_key']: row['id'] for row in conn.execute('SELECT id,staff_id_key FROM staff')}
    lookup = {group: {} for group in LOOKUPS.values()}
    for row in conn.execute('SELECT id,group_name,code,label FROM reference_values WHERE active=1'):
        if row['group_name'] not in lookup:
            continue
        if row['group_name'] == 'employment_types' and row['code'] not in StaffPolicy.employment_types:
            continue
        for value in (row['code'], row['label']):
            lookup[row['group_name']].setdefault(normalized(value), set()).add(row['id'])
    plan, seen = [], {}
    for row_number, (values, formulas) in enumerate(rows[1:], 2):
        if not any(_filled(value) for value in values):
            continue
        row_count += 1
        if row_count > MAX_EMPLOYEES:
            raise MasterlistError('LIMIT', 'Import no more than 500 employees at a time.')
        errors = {}
        if any(_filled(value) for value in values[len(fields):]):
            errors[''] = 'A value has no column heading. Use the downloaded import template.'
        form = {}
        for index, field in enumerate(fields):
            value = values[index] if index < len(values) else ''
            if isinstance(value, str) and len(value) > MAX_CELL_CHARACTERS:
                errors[field] = 'Use a cell value of no more than 3000 characters.'
                value = ''
            elif index in formulas:
                errors[field] = 'Formulas and spreadsheet error cells are not accepted.'
            if isinstance(value, (date, datetime)) and field in ('start_date', 'date_of_birth'):
                value = value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
            if value is not None and not isinstance(value, str) and field in ('staff_id', 'supervisor_staff_id'):
                errors[field] = 'Format Staff IDs as text to preserve the complete identifier.'
            form[field] = str(value).strip() if value is not None else ''
        key = normalized(form.get('staff_id', ''))
        if key in seen:
            errors['staff_id'] = 'This Staff ID is repeated in the uploaded file.'
        elif key in existing:
            errors['staff_id'] = 'This Staff ID already exists. Existing profiles are not overwritten.'
        seen[key] = row_number
        for field, group in LOOKUPS.items():
            value = form.get(field, '')
            matches = lookup[group].get(normalized(value), set()) if value else set()
            if value and len(matches) != 1:
                errors[field] = 'Use an unambiguous active reference label or code listed on this page.'
            form[field] = str(next(iter(matches))) if len(matches) == 1 else ''
        form['supervisor_id'] = ''
        data, core_errors = repository.validate(form)
        profile, documents, profile_errors = validate_profile(form, document_hosts=current_app.config['DOCUMENT_HOSTS'])
        for field, message in {**core_errors, **profile_errors}.items():
            errors.setdefault(field, message)
        supervisor_key = normalized(form.get('supervisor_staff_id', ''))
        if supervisor_key and supervisor_key == key:
            errors['supervisor_staff_id'] = 'An employee cannot supervise themselves.'
        for field, message in errors.items():
            issue(row_number, field, message)
        plan.append(dict(row=row_number, key=key, data=data, profile=profile,
                         documents=documents, supervisor_key=supervisor_key))
    if not row_count:
        issue(2, 'staff_id', 'Add at least one employee row below the headings.')
    by_key = {item['key']: item for item in plan}
    for item in plan:
        supervisor = item['supervisor_key']
        if supervisor and supervisor not in existing and supervisor not in by_key:
            issue(item['row'], 'supervisor_staff_id', 'The supervisor Staff ID is not in the directory or this file.')
        visited, cursor = set(), item['key']
        while cursor in by_key:
            if cursor in visited:
                issue(item['row'], 'supervisor_staff_id', 'Supervisor relationships must not form a cycle.')
                break
            visited.add(cursor)
            cursor = by_key[cursor]['supervisor_key']
    return plan, dict(ok=issue_count == 0, row_count=row_count, issue_count=issue_count, issues=issues)


def _source():
    upload = request.files.get('file')
    if not upload or not upload.filename:
        raise MasterlistError('MISSING_FILE', 'Choose an XLSX or UTF-8 CSV file.')
    raw, _, extension = _read_source(upload.stream, upload.filename)
    return raw, extension


def _binding(raw):
    return dict(file_sha256=hashlib.sha256(raw).hexdigest(), user_id=g.user['id'],
                session_version=g.user['session_version'],
                database_id=current_app.config['SESSION_DATABASE_ID'],
                session_hash=hashlib.sha256(session.get('csrf_token', '').encode()).hexdigest())


def _serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='confirmed-staff-import-v1')


def _plan_binding(plan):
    """Pin selected dictionary IDs and stable supervisor identities at preview."""
    existing = {row['staff_id_key']: row['id'] for row in get_db().execute('SELECT id,staff_id_key FROM staff')}
    batch_rows = {item['key']: item['row'] for item in plan}
    resolved = []
    for item in plan:
        supervisor = item['supervisor_key']
        resolved.append(dict(row=item['row'], references={field: item['data'][field] for field in LOOKUPS},
                             supervisor_uuid=existing.get(supervisor),
                             supervisor_batch_row=batch_rows.get(supervisor)))
    return hashlib.sha256(json.dumps(resolved, sort_keys=True).encode()).hexdigest()


def _backup():
    database = current_app.config['DATABASE']
    if database == ':memory:':
        return
    folder = Path(database).resolve().parent / 'backups'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ('before-bulk-import-' + uuid.uuid4().hex + '.sqlite3')
    source = sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True, timeout=15)
    destination = sqlite3.connect(path)
    try:
        source.backup(destination)
        if destination.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise OSError('Backup validation failed.')
    finally:
        destination.close()
        source.close()
    try:
        path.chmod(0o600)
    except OSError:
        pass


def register_bulk_import(app, roles, audit):
    @app.get('/admin/staff-import')
    @roles('admin', 'hr')
    def bulk_import_page():
        return render_template('bulk_import.html', reference=references())

    @app.get('/admin/staff-import-template.csv')
    @roles('admin', 'hr')
    def bulk_import_template():
        output = io.StringIO(newline='')
        csv.writer(output).writerow(HEADERS.values())
        return Response('\ufeff' + output.getvalue(), mimetype='text/csv',
                        headers={'Content-Disposition': 'attachment; filename=staff-bulk-import-template.csv'})

    @app.post('/admin/staff-import/preview')
    @roles('admin', 'hr')
    def bulk_import_preview():
        try:
            raw, extension = _source()
            plan, report = build_plan(raw, extension)
        except MasterlistError as error:
            return jsonify(ok=False, message=str(error), issues=[], issue_count=1, row_count=0), 400
        if report['ok']:
            report['preview_token'] = _serializer().dumps(dict(**_binding(raw), extension=extension,
                                                              row_count=report['row_count'],
                                                              plan_hash=_plan_binding(plan), batch_id=secrets.token_urlsafe(24)))
        return jsonify(report), 200 if report['ok'] else 400

    @app.post('/admin/staff-import/commit')
    @roles('admin', 'hr')
    def bulk_import_commit():
        conn = get_db()
        try:
            raw, extension = _source()
            try:
                token = _serializer().loads(request.form.get('preview_token', ''), max_age=15 * 60)
                if (not isinstance(token, dict) or not token.get('batch_id') or token.get('extension') != extension or
                        any(token.get(key) != value for key, value in _binding(raw).items())):
                    raise BadSignature('Binding mismatch')
            except BadSignature:
                return jsonify(ok=False, message='Preview this file again before creating staff profiles.'), 400
            batch = dict(batch_id=token['batch_id'], source_sha256=token['file_sha256'], count=token['row_count'])
            batch_json = json.dumps(batch, ensure_ascii=False)
            conn.execute('BEGIN IMMEDIATE')
            if conn.execute("SELECT 1 FROM audit_events WHERE action='staff_bulk_import_completed' AND changes_json=?", (batch_json,)).fetchone():
                conn.rollback()
                return jsonify(ok=False, message='This import was already completed. Refresh the staff directory.'), 409
            plan, report = build_plan(raw, extension)
            if not report['ok'] or report['row_count'] != token['row_count']:
                conn.rollback()
                return jsonify(report), 409
            if token.get('plan_hash') != _plan_binding(plan):
                conn.rollback()
                return jsonify(ok=False, message='A selected reference or supervisor changed. Preview this file again before creating profiles.'), 409
            # A separate read-only connection can back up the unchanged database
            # under this reserved writer lock, before the first data mutation.
            _backup()
            ids = {item['key']: str(uuid.uuid4()) for item in plan}
            existing = {row['staff_id_key']: row['id'] for row in conn.execute('SELECT id,staff_id_key FROM staff')}
            stamp = now()
            repository = StaffRepository(conn)
            for item in plan:
                staff_pk = ids[item['key']]
                repository.insert(staff_pk, item['data'], stamp, g.user['id'])
                save_profile(conn, staff_pk, item['profile'], item['documents'], g.user['id'], stamp)
                audit('staff_created', staff_pk, {'fields': list(StaffPolicy.fields), 'source': 'bulk_import', 'batch_id': token['batch_id']})
            for item in plan:
                if item['supervisor_key']:
                    supervisor = ids.get(item['supervisor_key']) or existing[item['supervisor_key']]
                    conn.execute('UPDATE staff SET supervisor_id=? WHERE id=?', (supervisor, ids[item['key']]))
            audit('staff_bulk_import_completed', changes=batch)
            conn.commit()
            return jsonify(ok=True, created_count=len(plan), directory_url=url_for('staff_list'))
        except MasterlistError as error:
            conn.rollback()
            return jsonify(ok=False, message=str(error), issues=[], issue_count=1, row_count=0), 400
        except (sqlite3.Error, OSError):
            conn.rollback()
            return jsonify(ok=False, message='The import could not be completed. No profiles were created. Preview again or contact an administrator.'), 409
