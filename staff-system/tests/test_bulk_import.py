"""Isolated batch-import regressions. All accounts and employee data are fictional.

Run from staff-system: python -m unittest tests.test_bulk_import -v
All application data lives in disposable test folders.
"""
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_STORED
import csv
import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

from openpyxl import Workbook
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import create_app
from db import normalized, now
from staff_profile import DOCUMENT_KINDS, PROFILE_LABELS, load_documents


FORM = '/admin/staff-import'
PREVIEW = FORM + '/preview'
COMMIT = FORM + '/commit'
TEMPLATE = '/admin/staff-import-template.csv'
HEADERS = ['Staff ID', 'Full name', 'Department', 'Position', 'Staff status', 'Employment start date']
PASSWORD = 'Fictional-bulk-import-password-746!'
PRIVATE = {
    'job_level': 'Senior Officer', 'personal_email': 'fictional.personal@example.test',
    'work_email': 'fictional.work@example.test', 'whatsapp': '+00 000 123 789',
    'emergency_contact_name': 'Fictional Emergency Sentinel',
    'emergency_contact_phone': '+00 000 987 123',
    'emergency_contact_relationship': 'Fictional relationship',
    'date_of_birth': '1993-02-17', 'gender': 'Female',
    'current_address': 'Fictional Private Residence Sentinel',
    'previous_position': 'Fictional Previous Position Sentinel',
    'assignment_experience': 'Fictional Assignment Sentinel',
    'highest_education': 'Fictional Education Sentinel',
    'field_of_study': 'Fictional Study Sentinel', 'skills': 'Fictional Skills Sentinel',
    'certifications': 'Fictional Certification Sentinel',
    'languages': 'Fictional Language Sentinel', 'specialization': 'Fictional Specialty Sentinel',
}


class _Csrf(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.token = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input' and attrs.get('name') == 'csrf_token':
            self.token = attrs.get('value')
        if tag == 'meta' and attrs.get('name') == 'csrf-token':
            self.token = attrs.get('content')


class BulkImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='.bulk-', dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / 'staff.sqlite3'
        self.app = self.make_app(self.database)
        self.client = self.login(self.app)

    def make_app(self, database):
        app = create_app(dict(TESTING=True, DATABASE=str(database),
            SECRET_KEY='fictional-isolated-bulk-test-signing-key', CSRF_ENABLED=True, DEMO=False))
        password_hash = generate_password_hash(PASSWORD, method='pbkdf2:sha256:1000')
        with self.db(database) as conn:
            for username, role in (('bulkadmin', 'admin'), ('bulkhr', 'hr'), ('bulkviewer', 'viewer')):
                conn.execute('INSERT INTO users(username,display_name,password_hash,role,created_at) VALUES(?,?,?,?,?)',
                    (username, 'Fictional ' + role, password_hash, role, now()))
        return app

    @contextmanager
    def db(self, database=None):
        conn = sqlite3.connect(str(database or self.database))
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def login(self, app, username='bulkadmin'):
        client = app.test_client()
        token = _Csrf(client.get('/login').get_data(as_text=True)).token
        self.assertTrue(token)
        response = client.post('/login', data=dict(username=username, password=PASSWORD, csrf_token=token))
        self.assertIn(response.status_code, (302, 303))
        self.assertEqual(client.get('/').status_code, 200)
        return client

    def csrf(self, client=None):
        client = client or self.client
        response = client.get('/')
        self.assertEqual(response.status_code, 200)
        token = _Csrf(response.get_data(as_text=True)).token
        self.assertTrue(token)
        return token

    def row(self, staff_id='BULK-001', **extra):
        return dict(zip(HEADERS, (staff_id, 'Fictional Import Employee Sentinel',
            'Operations', 'Coordinator', 'Active', '2026-12-01')), **extra)

    def csv_file(self, rows, headers=None):
        headers = list(headers or dict.fromkeys(key for row in rows for key in row))
        text = io.StringIO(newline='')
        writer = csv.DictWriter(text, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)
        return text.getvalue().encode('utf-8')

    def xlsx_file(self, rows, headers=None, extra_sheet=False):
        headers = headers or list(dict.fromkeys(key for row in rows for key in row))
        book = Workbook()
        sheet = book.active
        sheet.title = 'Fictional batch'
        sheet.append(headers)
        for row in rows:
            sheet.append([row.get(key, '') for key in headers])
        if extra_sheet:
            book.create_sheet('Not an employee batch').append(['Unrelated'])
        output = io.BytesIO()
        book.save(output)
        book.close()
        return output.getvalue()

    def shared_string_xlsx(self, value):
        """Create a real shared-string cell, without a compression-ratio trap."""
        source = self.xlsx_file([self.row()])
        ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
        with ZipFile(io.BytesIO(source)) as archive:
            parts = {name: archive.read(name) for name in archive.namelist()}
        sheet = ET.fromstring(parts['xl/worksheets/sheet1.xml'])
        cell = sheet.find('.//{' + ns + '}c[@r="B2"]')
        self.assertIsNotNone(cell)
        cell.set('t', 's')
        for child in list(cell):
            cell.remove(child)
        ET.SubElement(cell, '{' + ns + '}v').text = '0'
        parts['xl/worksheets/sheet1.xml'] = ET.tostring(sheet, encoding='utf-8')
        strings = ET.Element('{' + ns + '}sst', count='1', uniqueCount='1')
        item = ET.SubElement(strings, '{' + ns + '}si')
        text = ET.SubElement(item, '{' + ns + '}t', {'{http://www.w3.org/XML/1998/namespace}space': 'preserve'})
        text.text = value
        parts['xl/sharedStrings.xml'] = ET.tostring(strings, encoding='utf-8')
        types_ns = 'http://schemas.openxmlformats.org/package/2006/content-types'
        types = ET.fromstring(parts['[Content_Types].xml'])
        ET.SubElement(types, '{' + types_ns + '}Override', PartName='/xl/sharedStrings.xml',
            ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml')
        parts['[Content_Types].xml'] = ET.tostring(types, encoding='utf-8')
        rel_ns = 'http://schemas.openxmlformats.org/package/2006/relationships'
        relationships = ET.fromstring(parts['xl/_rels/workbook.xml.rels'])
        ET.SubElement(relationships, '{' + rel_ns + '}Relationship', Id='fictionalSharedStrings',
            Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings',
            Target='sharedStrings.xml')
        parts['xl/_rels/workbook.xml.rels'] = ET.tostring(relationships, encoding='utf-8')
        output = io.BytesIO()
        with ZipFile(output, 'w', compression=ZIP_STORED) as archive:
            for name, data in parts.items():
                archive.writestr(name, data)
        return output.getvalue()

    def upload(self, path, blob, *, filename='fictional.csv', token=None, client=None, csrf=True):
        client = client or self.client
        data = {'file': (io.BytesIO(blob), filename)}
        if csrf:
            data['csrf_token'] = self.csrf(client)
        if token is not None:
            data['preview_token'] = token
        response = client.post(path, data=data, content_type='multipart/form-data')
        # Werkzeug's test client may spool its synthetic HTTP request body even
        # though the application's upload stream remains in memory. Close that
        # test-fixture stream explicitly, including on an early 413 rejection.
        response.request.environ['wsgi.input'].close()
        return response

    def preview(self, blob, *, filename='fictional.csv', client=None):
        response = self.upload(PREVIEW, blob, filename=filename, client=client)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        result = response.get_json()
        self.assertIs(result.get('ok'), True)
        self.assertEqual(result.get('issues'), [])
        self.assertEqual(result.get('issue_count'), 0)
        self.assertTrue(result.get('preview_token'))
        return result

    def commit(self, blob, token, *, filename='fictional.csv', client=None):
        return self.upload(COMMIT, blob, filename=filename, token=token, client=client)

    def assert_rejected(self, response, statuses=(400, 409, 422)):
        self.assertIn(response.status_code, statuses, response.get_data(as_text=True))
        if response.is_json:
            self.assertIsNot(response.get_json().get('ok'), True)

    def counts(self):
        with self.db() as conn:
            return {table: conn.execute('SELECT count(*) FROM ' + table).fetchone()[0]
                    for table in ('staff', 'staff_details', 'staff_documents', 'audit_events', 'employment_history')}

    def backup_count(self):
        return len(list((Path(self.temp.name) / 'backups').glob('*.sqlite3')))

    def assert_no_values(self, response, values):
        text = response.get_data(as_text=True)
        for value in values:
            self.assertNotIn(value, text)
            self.assertNotIn(json.dumps(value)[1:-1], text)

    def import_rows(self, rows):
        blob = self.csv_file(rows)
        token = self.preview(blob)['preview_token']
        response = self.commit(blob, token)
        self.assertIn(response.status_code, (200, 201), response.get_data(as_text=True))
        self.assertIs(response.get_json().get('ok'), True)
        return response

    def test_admin_hr_and_viewer_route_permissions_and_csv_template(self):
        for username in ('bulkadmin', 'bulkhr'):
            client = self.login(self.app, username)
            self.assertEqual(client.get(FORM).status_code, 200)
            response = client.get(TEMPLATE)
            self.assertEqual(response.status_code, 200)
            fields = next(csv.reader(io.StringIO(response.get_data(as_text=True).lstrip('\ufeff'))))
            self.assertTrue(set(HEADERS).issubset(fields))
        viewer = self.login(self.app, 'bulkviewer')
        for path in (FORM, TEMPLATE):
            self.assertEqual(viewer.get(path).status_code, 403)
        blob = self.csv_file([self.row()])
        for path in (PREVIEW, COMMIT):
            self.assertEqual(self.upload(path, blob, token='invalid', client=viewer).status_code, 403)
        anonymous = self.app.test_client()
        self.assertIn(anonymous.get(FORM).status_code, (302, 303, 401))
        self.assertIn(anonymous.get(TEMPLATE).status_code, (302, 303, 401))
        token = _Csrf(anonymous.get('/login').get_data(as_text=True)).token
        for path in (PREVIEW, COMMIT):
            response = anonymous.post(path, data={'file': (io.BytesIO(blob), 'fictional.csv'),
                'csrf_token': token, 'preview_token': 'invalid'}, content_type='multipart/form-data')
            response.request.environ['wsgi.input'].close()
            self.assertIn(response.status_code, (302, 303, 401))
        self.assertEqual(self.counts()['staff'], 0)

    def test_preview_and_commit_require_csrf(self):
        blob = self.csv_file([self.row()])
        for path in (PREVIEW, COMMIT):
            self.assert_rejected(self.upload(path, blob, token='invalid', csrf=False), (400, 403))
        self.assertEqual(self.counts()['staff'], 0)

    def test_preview_has_aggregate_results_no_writes_or_employee_values(self):
        row = self.row(**{'Email address': 'fictional.preview.secret@example.test',
                         'Phone number': '+00 000 111 999', 'Current residential address': PRIVATE['current_address']})
        before = self.counts()
        response = self.upload(PREVIEW, self.csv_file([row]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['row_count'], 1)
        self.assertEqual(self.counts(), before)
        self.assert_no_values(response, [row['Staff ID'], row['Full name'], row['Email address'],
                                         row['Phone number'], row['Current residential address']])

    def test_commit_creates_uuid_profile_defaults_audit_and_prewrite_backup(self):
        row = self.row(**{'Email address': 'fictional.core@example.test', 'Phone number': '+00 000 456 123',
                         'Work location': 'Main office', 'Employment type': 'Full-time',
                         **{PROFILE_LABELS[key]: value for key, value in PRIVATE.items()}})
        response = self.import_rows([row, self.row('BULK-002')])
        self.assertEqual(response.get_json()['created_count'], 2)
        self.assertEqual(urlsplit(response.get_json()['directory_url']).path, '/staff')
        with self.db() as conn:
            records = conn.execute('SELECT * FROM staff ORDER BY staff_id').fetchall()
            self.assertEqual(len(records), 2)
            for record in records:
                self.assertEqual(str(uuid.UUID(record['id'])), record['id'])
                self.assertEqual(record['staff_id_key'], normalized(record['staff_id']))
                details = conn.execute('SELECT * FROM staff_details WHERE staff_id=?', (record['id'],)).fetchone()
                self.assertIsNotNone(details)
                documents = load_documents(conn, record['id'])
                self.assertEqual(len(documents), len(DOCUMENT_KINDS))
                self.assertTrue(all(item['status'] == 'not_recorded' and not item['document_url'] for item in documents))
                self.assertGreater(conn.execute('SELECT count(*) FROM audit_events WHERE staff_id=?', (record['id'],)).fetchone()[0], 0)
            details = conn.execute('SELECT * FROM staff_details WHERE staff_id=?', (records[0]['id'],)).fetchone()
            for key, value in PRIVATE.items():
                self.assertEqual(details[key], value, key)
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
        backups = [path for path in Path(self.temp.name).rglob('*.sqlite3') if path != self.database]
        self.assertTrue(backups, 'No pre-import SQLite backup was found in the isolated database directory.')
        for path in backups:
            conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
            try:
                self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                self.assertEqual(conn.execute('SELECT count(*) FROM staff').fetchone()[0], 0)
            finally:
                conn.close()

    def test_new_staff_appear_in_api_without_optional_private_fields(self):
        self.import_rows([self.row(**{PROFILE_LABELS[key]: value for key, value in PRIVATE.items()},
                                   **{'Email address': 'fictional.api.private@example.test', 'Phone number': '+00 000 999 888'})])
        token = 'staff_fictional_bulk_api_read_token'
        expires = (datetime.now(timezone.utc) + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
        with self.db() as conn:
            owner = conn.execute("SELECT id FROM users WHERE username='bulkadmin'").fetchone()[0]
            conn.execute('INSERT INTO api_tokens(name,token_hash,created_by,created_at,expires_at) VALUES(?,?,?,?,?)',
                ('Fictional API test', hashlib.sha256(token.encode()).hexdigest(), owner, now(), expires))
        response = self.client.get('/api/v1/staff', headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['pagination']['total'], 1)
        self.assertEqual(response.get_json()['data'][0]['staff_id'], 'BULK-001')
        self.assertTrue(set(PRIVATE).isdisjoint(response.get_json()['data'][0]))
        self.assertNotIn('email', response.get_json()['data'][0])
        self.assertNotIn('phone', response.get_json()['data'][0])
        self.assert_no_values(response, [*PRIVATE.values(), 'fictional.api.private@example.test', '+00 000 999 888'])

    def test_tampered_token_different_file_and_replay_are_rejected(self):
        blob = self.csv_file([self.row()])
        token = self.preview(blob)['preview_token']
        tampered = ('A' if token[0] != 'A' else 'B') + token[1:]
        self.assert_rejected(self.commit(blob, tampered))
        self.assert_rejected(self.commit(self.csv_file([self.row('BULK-DIFFERENT')]), token))
        self.assertEqual(self.counts()['staff'], 0)
        response = self.commit(blob, token)
        self.assertIn(response.status_code, (200, 201), response.get_data(as_text=True))
        backups = self.backup_count()
        self.assert_rejected(self.commit(blob, token))
        self.assertEqual(self.backup_count(), backups, 'Rejected replay created an unnecessary backup.')
        self.assertEqual(self.counts()['staff'], 1)

    def test_token_is_bound_to_user_and_browser_session(self):
        blob = self.csv_file([self.row()])
        token = self.preview(blob)['preview_token']
        other_user = self.login(self.app, 'bulkhr')
        self.assert_rejected(self.commit(blob, token, client=other_user))
        other_session = self.login(self.app)
        self.assert_rejected(self.commit(blob, token, client=other_session))
        self.assertEqual(self.counts()['staff'], 0)

    def test_token_is_bound_to_database_even_with_same_user_ids_and_secret(self):
        blob = self.csv_file([self.row()])
        token = self.preview(blob)['preview_token']
        other_database = Path(self.temp.name) / 'other.sqlite3'
        other_app = self.make_app(other_database)
        other_client = self.login(other_app)
        self.assert_rejected(self.commit(blob, token, client=other_client))
        with self.db(other_database) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM staff').fetchone()[0], 0)

    def test_preview_token_expires_after_fifteen_minutes(self):
        blob = self.csv_file([self.row()])
        token = self.preview(blob)['preview_token']
        later = time.time() + 16 * 60
        with patch('time.time', return_value=later):
            self.assert_rejected(self.commit(blob, token))
        self.assertEqual(self.counts()['staff'], 0)

    def test_mixed_valid_invalid_preview_returns_generic_errors_and_no_partial_import(self):
        invalid = self.row('PRIVATE-BAD-ID-SENTINEL', **{'Email address': 'PRIVATE-BAD-EMAIL-SENTINEL'})
        invalid['Department'] = 'PRIVATE-UNKNOWN-DEPARTMENT-SENTINEL'
        invalid['Full name'] = 'PRIVATE-BAD-NAME-SENTINEL'
        before = self.counts()
        response = self.upload(PREVIEW, self.csv_file([self.row(), invalid]))
        self.assert_rejected(response)
        result = response.get_json()
        self.assertGreater(result['issue_count'], 0)
        self.assertTrue(result['issues'])
        self.assertFalse(result.get('preview_token'))
        self.assert_no_values(response, [invalid[key] for key in ('Staff ID', 'Full name', 'Department', 'Email address')])
        self.assertEqual(self.counts(), before)

    def test_normalized_duplicate_staff_ids_within_file_are_rejected(self):
        response = self.upload(PREVIEW, self.csv_file([self.row('ＢＵＬＫ-００１'), self.row('bulk-001')]))
        self.assert_rejected(response)
        self.assertEqual(self.counts()['staff'], 0)

    def test_existing_staff_is_not_overwritten_by_an_import(self):
        self.import_rows([self.row()])
        with self.db() as conn:
            before = dict(conn.execute('SELECT * FROM staff').fetchone())
        duplicate = self.row('bulk-001')
        duplicate['Full name'] = 'Fictional Attempted Overwrite Sentinel'
        self.assert_rejected(self.upload(PREVIEW, self.csv_file([duplicate])))
        with self.db() as conn:
            self.assertEqual(dict(conn.execute('SELECT * FROM staff').fetchone()), before)

    def test_commit_revalidates_late_duplicate_and_never_inserts_other_batch_rows(self):
        blob = self.csv_file([self.row('BULK-NEW'), self.row('BULK-RACE')])
        token = self.preview(blob)['preview_token']
        self.import_rows([self.row('BULK-RACE')])
        before = self.counts()
        backups = self.backup_count()
        self.assert_rejected(self.commit(blob, token))
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.backup_count(), backups, 'Stale duplicate preview created an unnecessary backup.')
        with self.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM staff WHERE staff_id='BULK-NEW'").fetchone()[0], 0)

    def test_commit_revalidates_reference_deactivated_after_preview(self):
        blob = self.csv_file([self.row()])
        token = self.preview(blob)['preview_token']
        with self.db() as conn:
            conn.execute("UPDATE reference_values SET active=0 WHERE group_name='departments' AND label='Operations'")
        backups = self.backup_count()
        self.assert_rejected(self.commit(blob, token))
        self.assertEqual(self.backup_count(), backups, 'Stale reference preview created an unnecessary backup.')
        self.assertEqual(self.counts()['staff'], 0)

    def test_mid_commit_database_failure_rolls_back_every_row_profile_and_audit(self):
        from bulk_import import save_profile
        blob = self.csv_file([self.row('BULK-FIRST'), self.row('BULK-SECOND')])
        token = self.preview(blob)['preview_token']
        before = self.counts()
        calls = []

        def fail_second_profile(*args, **kwargs):
            calls.append(True)
            if len(calls) == 2:
                raise sqlite3.IntegrityError('FICTIONAL-INTERNAL-FAILURE-SENTINEL')
            return save_profile(*args, **kwargs)

        with patch('bulk_import.save_profile', side_effect=fail_second_profile):
            response = self.commit(blob, token)
        self.assertEqual(len(calls), 2)
        self.assert_rejected(response, (400, 409, 422, 500))
        self.assert_no_values(response, ['FICTIONAL-INTERNAL-FAILURE-SENTINEL'])
        self.assertEqual(self.counts(), before)
        with self.db() as conn:
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_required_fields_bad_dates_and_unknown_or_inactive_references(self):
        cases = [('Full name', ''), ('Employment start date', '2026-02-30'),
                 ('Department', 'Fictional Unknown Department'), ('Position', 'Fictional Unknown Position'),
                 ('Staff status', 'Fictional Unknown Status'), ('Work location', 'Fictional Unknown Location')]
        with self.db() as conn:
            conn.execute("UPDATE reference_values SET active=0 WHERE group_name='positions' AND label='Assistant'")
        cases.append(('Position', 'Assistant'))
        for field, value in cases:
            with self.subTest(field=field, value=value):
                self.assert_rejected(self.upload(PREVIEW, self.csv_file([self.row(**{field: value})])))
        self.assertEqual(self.counts()['staff'], 0)

    def test_permanent_is_not_inferred_as_an_employment_type(self):
        with self.db() as conn:
            conn.execute("INSERT INTO reference_values(group_name,code,label,active) VALUES('employment_types','permanent','Permanent',1)")
        self.assert_rejected(self.upload(PREVIEW, self.csv_file([self.row(**{'Employment type': 'Permanent'})])))
        self.assertEqual(self.counts()['staff'], 0)

    def test_supervisor_forward_reference_is_resolved_to_new_uuid(self):
        self.import_rows([self.row('BULK-REPORT', **{'Supervisor Staff ID': 'BULK-MANAGER'}), self.row('BULK-MANAGER')])
        with self.db() as conn:
            manager = conn.execute("SELECT id FROM staff WHERE staff_id='BULK-MANAGER'").fetchone()[0]
            report = conn.execute("SELECT supervisor_id FROM staff WHERE staff_id='BULK-REPORT'").fetchone()[0]
            self.assertEqual(report, manager)
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_supervisor_cycles_self_and_unknown_ids_are_rejected(self):
        cases = ([self.row('BULK-A', **{'Supervisor Staff ID': 'BULK-A'})],
                 [self.row('BULK-A', **{'Supervisor Staff ID': 'BULK-B'}),
                  self.row('BULK-B', **{'Supervisor Staff ID': 'BULK-A'})],
                 [self.row('BULK-A', **{'Supervisor Staff ID': 'BULK-UNKNOWN'})])
        for rows in cases:
            with self.subTest(rows=len(rows)):
                self.assert_rejected(self.upload(PREVIEW, self.csv_file(rows)))
        self.assertEqual(self.counts()['staff'], 0)

    def test_stale_supervisor_id_reuse_cannot_silently_bind_a_different_uuid(self):
        self.import_rows([self.row('BULK-MANAGER')])
        blob = self.csv_file([self.row('BULK-REPORT', **{'Supervisor Staff ID': 'BULK-MANAGER'})])
        token = self.preview(blob)['preview_token']
        with self.db() as conn:
            original_uuid = conn.execute("SELECT id FROM staff WHERE staff_id='BULK-MANAGER'").fetchone()[0]
            conn.execute('UPDATE staff SET staff_id=?,staff_id_key=? WHERE id=?',
                         ('BULK-RENAMED', normalized('BULK-RENAMED'), original_uuid))
        self.import_rows([self.row('BULK-MANAGER')])
        with self.db() as conn:
            replacement_uuid = conn.execute("SELECT id FROM staff WHERE staff_id='BULK-MANAGER'").fetchone()[0]
            self.assertNotEqual(original_uuid, replacement_uuid)
        before = self.counts()
        backups = self.backup_count()
        self.assert_rejected(self.commit(blob, token))
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.backup_count(), backups, 'Changed supervisor identity created an unnecessary backup.')
        with self.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM staff WHERE staff_id='BULK-REPORT'").fetchone()[0], 0)

    def test_flat_single_sheet_xlsx_and_native_date_cells_import(self):
        row = self.row()
        row['Employment start date'] = date(2026, 12, 1)
        blob = self.xlsx_file([row])
        result = self.preview(blob, filename='fictional.xlsx')
        self.assertEqual(result['row_count'], 1)
        response = self.commit(blob, result['preview_token'], filename='fictional.xlsx')
        self.assertIn(response.status_code, (200, 201), response.get_data(as_text=True))
        with self.db() as conn:
            self.assertEqual(conn.execute('SELECT start_date FROM staff').fetchone()[0], '2026-12-01')

    def test_multisheet_xlsx_is_rejected_instead_of_silently_skipping_a_sheet(self):
        response = self.upload(PREVIEW, self.xlsx_file([self.row()], extra_sheet=True), filename='fictional.xlsx')
        self.assert_rejected(response)
        self.assertEqual(self.counts()['staff'], 0)

    def test_xlsx_identifiers_must_be_text_and_text_leading_zeros_are_preserved(self):
        numeric = self.row()
        numeric['Staff ID'] = 123
        response = self.upload(PREVIEW, self.xlsx_file([numeric]), filename='fictional.xlsx')
        self.assert_rejected(response)
        self.assertTrue(any('text' in issue['message'].lower() for issue in response.get_json()['issues']))
        blob = self.xlsx_file([self.row('00123')])
        token = self.preview(blob, filename='fictional.xlsx')['preview_token']
        response = self.commit(blob, token, filename='fictional.xlsx')
        self.assertIn(response.status_code, (200, 201), response.get_data(as_text=True))
        with self.db() as conn:
            self.assertEqual(conn.execute('SELECT staff_id FROM staff').fetchone()[0], '00123')

    def test_xlsx_formulas_are_rejected_without_echo_or_evaluation(self):
        row = self.row()
        formula = '=CONCAT("PRIVATE-FORMULA-SENTINEL", "NEVER-EXECUTE")'
        row['Full name'] = formula
        response = self.upload(PREVIEW, self.xlsx_file([row]), filename='fictional.xlsx')
        self.assert_rejected(response)
        self.assert_no_values(response, [formula, 'PRIVATE-FORMULA-SENTINEL'])
        self.assertEqual(self.counts()['staff'], 0)

    def test_five_hundred_row_limit_is_checked_without_partial_import(self):
        rows = [self.row(f'BULK-{i:04}') for i in range(501)]
        self.assertEqual(self.preview(self.csv_file(rows[:500]))['row_count'], 500)
        self.assert_rejected(self.upload(PREVIEW, self.csv_file(rows)))
        self.assertEqual(self.counts()['staff'], 0)

    def test_upload_size_invalid_utf8_and_unsupported_files_are_rejected(self):
        oversized = b'Staff ID,Full name\n' + b'X' * (2 * 1024 * 1024)
        self.assert_rejected(self.upload(PREVIEW, oversized), (400, 413))
        self.assert_rejected(self.upload(PREVIEW, b'\xff\xfe\x00not utf8'), (400, 422))
        self.assert_rejected(self.upload(PREVIEW, self.csv_file([self.row()]), filename='fictional.xls'), (400, 415, 422))
        self.assertEqual(self.counts()['staff'], 0)

    def test_oversized_padded_csv_cells_and_headers_have_generic_errors_without_echo(self):
        sentinel = 'FICTIONAL-PRIVATE-OVERSIZED-CELL-SENTINEL'
        padded = ' ' * 50000 + sentinel
        rows = self.row()
        rows['Full name'] = padded
        before = self.counts()
        response = self.upload(PREVIEW, self.csv_file([rows]))
        self.assert_rejected(response)
        self.assert_no_values(response, [sentinel])
        self.assertEqual(self.counts(), before)
        long_header = ' ' * 10000 + 'FICTIONAL-PRIVATE-HEADER-SENTINEL'
        response = self.upload(PREVIEW, self.csv_file([self.row()], headers=HEADERS + [long_header]))
        self.assert_rejected(response)
        self.assert_no_values(response, ['FICTIONAL-PRIVATE-HEADER-SENTINEL'])
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.backup_count(), 0)

    def test_oversized_xlsx_shared_string_is_rejected_without_echo_or_writes(self):
        sentinel = 'FICTIONAL-PRIVATE-SHAREDSTRING-SENTINEL'
        padded = ' ' * 10000 + sentinel
        blob = self.shared_string_xlsx(padded)
        # Confirm this fixture actually exercises OOXML shared strings and can
        # be read as XLSX; do not let a malformed fixture produce a false pass.
        from openpyxl import load_workbook
        book = load_workbook(io.BytesIO(blob), read_only=True, data_only=False)
        try:
            self.assertEqual(book.worksheets[0]['B2'].value, padded)
        finally:
            book.close()
        before = self.counts()
        response = self.upload(PREVIEW, blob, filename='fictional.xlsx')
        self.assert_rejected(response)
        self.assert_no_values(response, [sentinel])
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.backup_count(), 0)


if __name__ == '__main__':
    unittest.main()
