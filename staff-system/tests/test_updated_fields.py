"""Private profile and preview regressions; fictional data only."""

from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED, ZIP_BZIP2, ZIP_LZMA
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import Workbook
from app import create_app
from db import init_db
from tests.test_system import FormParser, SystemTestCase

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = {
    'job_level': 'Senior Officer',
    'personal_email': 'fictional.private.contact@example.test',
    'work_email': 'fictional.new.work.contact@example.test',
    'whatsapp': '+00 000 555 111',
    'emergency_contact_name': 'Fictional Emergency Contact Sentinel',
    'emergency_contact_phone': '+00 000 222 444',
    'emergency_contact_relationship': 'Fictional emergency relationship',
    'date_of_birth': '1990-05-17',
    'gender': 'Female',
    'current_address': 'Fictional Private Residence Sentinel',
    'previous_position': 'Fictional Previous Position Sentinel',
    'assignment_experience': 'Fictional Assignment Experience Sentinel',
    'highest_education': 'Fictional Education Sentinel',
    'field_of_study': 'Fictional Field of Study Sentinel',
    'skills': 'Fictional Skills Sentinel',
    'certifications': 'Fictional Certifications Sentinel',
    'languages': 'Fictional Languages Sentinel',
    'specialization': 'Fictional Specialization Sentinel',
}
KINDS = ('id_card', 'family_card', 'tax_id', 'health_insurance',
         'employment_insurance', 'personnel_detail', 'code_of_conduct')
DOCUMENTS = {
    key: value
    for kind in KINDS
    for key, value in ((f'doc_{kind}_status', 'received'),
                       (f'doc_{kind}_url', f'https://files.example.test/file/d/fictional-private-{kind}/view'))
}
SECRET_VALUES = list(PRIVATE.values()) + [DOCUMENTS[f'doc_{kind}_url'] for kind in KINDS]


class EmploymentOptions(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.inside = False
        self.option = None
        self.options = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'select':
            self.inside = attrs.get('name') == 'employment_type_id'
        elif tag == 'option' and self.inside:
            self.option = {'value': attrs.get('value', ''), 'text': ''}

    def handle_data(self, data):
        if self.option is not None:
            self.option['text'] += data

    def handle_endtag(self, tag):
        if tag == 'option' and self.option is not None:
            self.options.append(self.option)
            self.option = None
        elif tag == 'select':
            self.inside = False


def synthetic_masterlist(destination):
    """Build an empty, entirely fictional test fixture with the source headers."""
    wb = Workbook()
    sheet = wb.active
    sheet.title = 'Sheet2'
    standalone = {'A': 'Name', 'E': 'Joining Date', 'H': 'DOB',
                  'N': 'ID Card', 'O': 'Family Card', 'P': 'Tax ID',
                  'Q': 'Gender', 'T': 'Personnel Detail Data',
                  'U': 'Code of Conduct', 'V': 'Signed Contract',
                  'W': 'Prev. Position', 'X': 'Experience Assign.', 'Y': 'Current Address'}
    for column, label in standalone.items():
        sheet[f'{column}2'] = label
        sheet.merge_cells(f'{column}2:{column}3')
    for address, label in [('B2:D2', 'Current'), ('F2:G2', 'On-Going Contract'),
                           ('I2:M2', 'Contact'), ('R2:S2', 'Insurance')]:
        sheet[address.split(':')[0]] = label
        sheet.merge_cells(address)
    for column, label in {'B': 'Position', 'C': 'Level', 'D': 'Department',
                          'F': 'Start', 'G': 'End', 'I': 'Personal Email',
                          'J': 'Work Email', 'K': 'Phone Number', 'L': 'Whatsapp',
                          'M': 'Emergency', 'R': 'Health', 'S': 'Employment'}.items():
        sheet[f'{column}3'] = label
    wb.save(destination)


class UpdatedProfileTests(SystemTestCase):
    def details(self, path):
        with self.db() as connection:
            row = connection.execute('SELECT * FROM staff_details WHERE staff_id = ?', (path.rsplit('/', 1)[1],)).fetchone()
        return dict(row) if row else None

    def documents(self, path):
        with self.db() as connection:
            rows = connection.execute('SELECT * FROM staff_documents WHERE staff_id = ?', (path.rsplit('/', 1)[1],)).fetchall()
        return {row['kind']: dict(row) for row in rows}

    def edit(self, path, core, extra=None):
        version = FormParser(self.client.get(path + '/edit').get_data(as_text=True)).inputs['version']
        return self.post(path + '/edit', {**core, 'version': version, **(extra or {})})

    def test_private_profile_and_all_document_kinds_are_persisted(self):
        path, _ = self.create_staff(**PRIVATE, **DOCUMENTS)
        details = self.details(path)
        self.assertIsNotNone(details)
        for field, value in PRIVATE.items():
            self.assertEqual(details[field], value, field)
        documents = self.documents(path)
        self.assertEqual(set(documents), set(KINDS))
        for kind, row in documents.items():
            self.assertEqual(row['status'], 'received')
            self.assertEqual(row['document_url'], DOCUMENTS[f'doc_{kind}_url'])
        html = self.client.get(path).get_data(as_text=True)
        for value in PRIVATE.values():
            self.assertIn(value, html)

    def test_existing_staff_creation_does_not_require_new_private_fields(self):
        path, _ = self.create_staff()
        details = self.details(path)
        if details:
            for field in PRIVATE:
                self.assertEqual(details[field], '', field)
        for row in self.documents(path).values():
            self.assertEqual(row['status'], 'not_recorded')
            self.assertEqual(row['document_url'], '')

    def test_missing_edit_fields_preserve_existing_private_values(self):
        path, core = self.create_staff(**PRIVATE, **DOCUMENTS)
        before_details, before_documents = self.details(path), self.documents(path)
        response = self.edit(path, core, {'full_name': 'Fictional Core-only Revision'})
        self.assertIn(response.status_code, (302, 303))
        self.assertEqual(self.details(path), before_details)
        after_documents = self.documents(path)
        self.assertEqual(set(after_documents), set(before_documents))
        for kind, row in before_documents.items():
            self.assertEqual(after_documents[kind]['status'], row['status'])
            self.assertEqual(after_documents[kind]['document_url'], row['document_url'])

    def test_explicit_empty_values_clear_private_fields_and_document_references(self):
        path, core = self.create_staff(**PRIVATE, **DOCUMENTS)
        clear = {field: '' for field in PRIVATE}
        for kind in KINDS:
            clear.update({f'doc_{kind}_status': 'not_recorded', f'doc_{kind}_url': ''})
        response = self.edit(path, core, clear)
        self.assertIn(response.status_code, (302, 303), response.get_data(as_text=True))
        self.assertTrue(all(self.details(path)[field] == '' for field in PRIVATE))
        self.assertTrue(all(row['status'] == 'not_recorded' and not row['document_url'] for row in self.documents(path).values()))

    def test_private_only_edit_increments_version_and_blocks_stale_overwrite(self):
        path, core = self.create_staff(**PRIVATE)
        old_version = FormParser(self.client.get(path + '/edit').get_data(as_text=True)).inputs['version']
        response = self.post(path + '/edit', {**core, 'version': old_version,
                                             'personal_email': 'fictional.changed.private@example.test'})
        self.assertIn(response.status_code, (302, 303))
        new_version = FormParser(self.client.get(path + '/edit').get_data(as_text=True)).inputs['version']
        self.assertEqual(int(new_version), int(old_version) + 1)
        stale = self.post(path + '/edit', {**core, 'version': old_version, 'personal_email': 'fictional.stale@example.test'})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.details(path)['personal_email'], 'fictional.changed.private@example.test')

    def test_private_changes_are_audited_without_private_values(self):
        path, core = self.create_staff(**PRIVATE, **DOCUMENTS)
        replacement = 'fictional.audit.changed.private@example.test'
        self.assertIn(self.edit(path, core, {'personal_email': replacement}).status_code, (302, 303))
        with self.db() as connection:
            events = [row[0] for row in connection.execute('SELECT changes_json FROM audit_events WHERE staff_id = ?', (path.rsplit('/', 1)[1],))]
        combined = '\n'.join(events)
        self.assertIn('personal_email', combined)
        for value in SECRET_VALUES + [replacement]:
            self.assertNotIn(value, combined)

    def test_invalid_private_dates_and_emails_do_not_partially_save(self):
        path, core = self.create_staff(**PRIVATE)
        invalid = [{'date_of_birth': '2026-02-30'}, {'date_of_birth': '2999-01-01'},
                   {'date_of_birth': '17/05/1990'}, {'personal_email': 'not-an-email'},
                   {'work_email': 'invalid-work-email'}]
        for extra in invalid:
            with self.subTest(extra=extra):
                response = self.edit(path, core, {**extra, 'full_name': 'Fictional Rejected Change'})
                self.assertEqual(response.status_code, 400)
                self.assertNotIn('Fictional Rejected Change', self.client.get(path).get_data(as_text=True))
                self.assertEqual(self.details(path)['personal_email'], PRIVATE['personal_email'])

    def test_document_status_and_unapproved_or_unsafe_urls_are_rejected(self):
        path, core = self.create_staff(**PRIVATE, **DOCUMENTS)
        invalid = [{'doc_id_card_status': 'invented-status'}]
        invalid += [{'doc_id_card_url': url} for url in (
            'http://files.example.test/file/d/fictional/view',
            'https://unapproved.example.test/fictional',
            'https://files.example.test.attacker.example.test/fictional',
            'https://files.example.test@attacker.example.test/fictional',
            'javascript:alert(1)', '//files.example.test/file/d/fictional/view',
        )]
        for extra in invalid:
            with self.subTest(extra=extra):
                response = self.edit(path, core, {**extra, 'full_name': 'Fictional Rejected Document Change'})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.documents(path)['id_card']['document_url'], DOCUMENTS['doc_id_card_url'])
                self.assertNotIn('Fictional Rejected Document Change', self.client.get(path).get_data(as_text=True))

    def test_configured_document_host_can_be_used(self):
        self.app.config['DOCUMENT_HOSTS'] = ('files.example.test', 'docs.example.test', 'approved.example.test')
        path, _ = self.create_staff(doc_id_card_status='received', doc_id_card_url='https://approved.example.test/fictional-document')
        self.assertEqual(self.documents(path)['id_card']['document_url'], 'https://approved.example.test/fictional-document')

    def test_private_text_is_html_escaped(self):
        value = '<script>alert("fictional-private-profile")</script>'
        path, _ = self.create_staff(skills=value)
        for endpoint in (path, path + '/edit'):
            html = self.client.get(endpoint).get_data(as_text=True)
            self.assertNotIn(value, html)
            self.assertIn('&lt;script&gt;', html)

    def test_hr_can_read_private_profile_but_viewer_cannot(self):
        path, _ = self.create_staff(**PRIVATE, **DOCUMENTS)
        self.create_user('updated-hr', 'hr')
        hr = self.login('updated-hr', client=self.app.test_client())
        self.assertIn(PRIVATE['current_address'], hr.get(path).get_data(as_text=True))
        self.create_user('updated-viewer', 'viewer')
        viewer = self.login('updated-viewer', client=self.app.test_client())
        for endpoint in ('/', '/staff', path):
            response = viewer.get(endpoint)
            self.assertEqual(response.status_code, 200)
            for value in SECRET_VALUES:
                self.assertNotIn(value, response.get_data(as_text=True), endpoint)
        self.assertEqual(viewer.get(path + '/completeness').status_code, 403)

    def test_api_and_csv_do_not_gain_new_private_fields_or_values(self):
        path, core = self.create_staff(**PRIVATE, **DOCUMENTS)
        response = self.post('/admin/integrations', {'name': 'Fictional private-field boundary', 'expires_in_days': '30'})
        token = re.search(r'staff_[A-Za-z0-9_-]{40,}', response.get_data(as_text=True)).group(0)
        headers = {'Authorization': 'Bearer ' + token}
        for endpoint in ('/api/v1/staff', '/api/v1' + path):
            response = self.client.get(endpoint, headers=headers)
            self.assertEqual(response.status_code, 200)
            payload = response.get_json()['data']
            records = payload if isinstance(payload, list) else [payload]
            for record in records:
                self.assertFalse(set(PRIVATE).intersection(record))
                self.assertNotIn('documents', record)
            for value in SECRET_VALUES:
                self.assertNotIn(value, response.get_data(as_text=True))
        csv_response = self.client.get('/staff/export.csv')
        self.assertEqual(csv_response.status_code, 200)
        csv = csv_response.get_data(as_text=True)
        for value in SECRET_VALUES:
            self.assertNotIn(value, csv)
        self.assertIn(core['email'], csv)

    def test_completeness_shows_labels_and_counts_without_private_values(self):
        path, _ = self.create_staff(**PRIVATE, **DOCUMENTS)
        response = self.client.get(path + '/completeness')
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertGreaterEqual(html.count('<tr'), 26)
        self.assertIn('personal email', html.lower())
        self.assertIn('current residential address', html.lower())
        for value in SECRET_VALUES:
            self.assertNotIn(value, html)


class DatabaseSessionIsolationTests(SystemTestCase):
    def test_same_secret_and_user_versions_cannot_share_a_session_across_databases(self):
        other_app = create_app({'TESTING': True,
                                'DATABASE': str(Path(self.temp.name) / 'other.sqlite3'),
                                'SECRET_KEY': self.app.config['SECRET_KEY'],
                                'CSRF_ENABLED': True, 'DEMO': False})
        other = other_app.test_client()
        response = self.post('/setup', {'username': 'otheradmin',
                                       'display_name': 'Fictional Other Administrator',
                                       'password': self.PASSWORD, 'password_confirm': self.PASSWORD}, client=other)
        self.assertIn(response.status_code, (302, 303))
        self.assertEqual(other.get('/staff').status_code, 200)
        with self.client.session_transaction() as first_session:
            first_id = first_session['user_id']
            first_version = first_session['session_version']
        with other.session_transaction() as second_session:
            self.assertEqual(first_id, second_session['user_id'])
            self.assertEqual(first_version, second_session['session_version'])
        cookie_name = self.app.config['SESSION_COOKIE_NAME']
        self.assertEqual(cookie_name, other_app.config['SESSION_COOKIE_NAME'])
        cookie = self.client.get_cookie(cookie_name)
        self.assertIsNotNone(cookie)
        other.set_cookie(cookie_name, cookie.value, domain='localhost')
        denied = other.get('/staff')
        self.assertIn(denied.status_code, (302, 303, 401))
        if denied.status_code in (302, 303):
            self.assertIn('/login', denied.headers['Location'])

    def test_legacy_session_without_database_binding_requires_reauthentication(self):
        with self.client.session_transaction() as session:
            session.pop('database_id', None)
        self.assertIn(self.client.get('/staff').status_code, (302, 303, 401))
        self.login()
        self.assertEqual(self.client.get('/staff').status_code, 200)


class WaitressConfigurationTests(SystemTestCase):
    def test_run_bounds_body_size_and_keeps_allowed_request_bodies_in_memory(self):
        import manage
        env = {'STAFF_DATABASE': self.database,
               'STAFF_SECRET_KEY': self.app.config['SECRET_KEY'],
               'STAFF_DEMO': '0', 'STAFF_COOKIE_SECURE': '0'}
        with patch.dict(os.environ, env), patch('waitress.serve') as serve:
            result = manage.main(['run', '--host', '127.0.0.1', '--port', '5099'])
        self.assertEqual(result, 0)
        serve.assert_called_once()
        settings = serve.call_args.kwargs
        self.assertEqual(settings['max_request_body_size'], 2 * 1024 * 1024 + 65536)
        self.assertGreater(settings['inbuf_overflow'], settings['max_request_body_size'])
        self.assertEqual(settings['host'], '127.0.0.1')
        self.assertFalse(Path(self.database + '.running').exists())


class EmploymentTypeTests(SystemTestCase):
    ALLOWED = {'Full-time', 'Part-time', 'Internship'}

    def active_types(self):
        with self.db() as connection:
            return {row['code']: row['id'] for row in connection.execute("SELECT id,code FROM reference_values WHERE group_name='employment_types' AND active=1")}

    def retired_type(self):
        with self.db() as connection:
            connection.execute("INSERT OR IGNORE INTO reference_values(group_name,code,label,active) VALUES('employment_types','permanent','Permanent',0)")
            connection.execute("UPDATE reference_values SET active=0 WHERE group_name='employment_types' AND code='permanent'")
            return connection.execute("SELECT id FROM reference_values WHERE group_name='employment_types' AND code='permanent'").fetchone()[0]

    def legacy_staff(self):
        path, core = self.create_staff()
        retired = self.retired_type()
        with self.db() as connection:
            connection.execute('UPDATE staff SET employment_type_id = ? WHERE id = ?', (retired, path.rsplit('/', 1)[1]))
        core['employment_type_id'] = str(retired)
        return path, core, retired

    def assert_three_options(self, html):
        options = EmploymentOptions(html).options
        self.assertEqual({option['text'].strip() for option in options if option['value']}, self.ALLOWED)
        self.assertFalse(any('Permanent' in option['text'] for option in options))

    def test_new_staff_form_has_exactly_three_active_employment_choices(self):
        self.assert_three_options(self.client.get('/staff/new').get_data(as_text=True))
        self.assertEqual(set(self.active_types()), {'full_time', 'part_time', 'intern'})

    def test_creation_accepts_three_choices_and_rejects_retired_even_with_hidden_flag(self):
        for code, reference_id in self.active_types().items():
            with self.subTest(code=code):
                path, _ = self.create_staff(employment_type_id=str(reference_id))
                self.assertEqual(self.client.get(path).status_code, 200)
        retired = self.retired_type()
        response = self.post('/staff/new', {**self.staff_data(employment_type_id=str(retired)), 'employment_type_unchanged': '1'})
        self.assertEqual(response.status_code, 400)

    def test_legacy_edit_dropdown_omits_permanent_and_blank_marker_preserves_old_fk(self):
        path, core, retired = self.legacy_staff()
        html = self.client.get(path + '/edit').get_data(as_text=True)
        self.assert_three_options(html)
        controls = FormParser(html)
        self.assertEqual(controls.inputs.get('employment_type_unchanged'), '1')
        response = self.post(path + '/edit', {**core, 'full_name': 'Fictional Unrelated Legacy Revision',
                                             'employment_type_id': '', 'employment_type_unchanged': controls.inputs['employment_type_unchanged'],
                                             'version': controls.inputs['version']})
        self.assertIn(response.status_code, (302, 303), response.get_data(as_text=True))
        with self.db() as connection:
            row = connection.execute('SELECT employment_type_id,full_name FROM staff WHERE id = ?', (path.rsplit('/', 1)[1],)).fetchone()
        self.assertEqual(row['employment_type_id'], retired)
        self.assertEqual(row['full_name'], 'Fictional Unrelated Legacy Revision')

    def test_existing_legacy_value_is_kept_until_explicitly_reclassified(self):
        path, core, retired = self.legacy_staff()
        version = FormParser(self.client.get(path + '/edit').get_data(as_text=True)).inputs['version']
        keep = self.post(path + '/edit', {**core, 'version': version})
        self.assertIn(keep.status_code, (302, 303))
        with self.db() as connection:
            self.assertEqual(connection.execute('SELECT employment_type_id FROM staff WHERE id = ?', (path.rsplit('/', 1)[1],)).fetchone()[0], retired)
        chosen = self.active_types()['part_time']
        version = FormParser(self.client.get(path + '/edit').get_data(as_text=True)).inputs['version']
        changed = self.post(path + '/edit', {**core, 'employment_type_id': str(chosen), 'version': version})
        self.assertIn(changed.status_code, (302, 303))
        with self.db() as connection:
            self.assertEqual(connection.execute('SELECT employment_type_id FROM staff WHERE id = ?', (path.rsplit('/', 1)[1],)).fetchone()[0], chosen)

    def test_reference_admin_cannot_reintroduce_other_employment_types(self):
        for label in ('Permanent', 'Consultant', 'Fixed term', 'Temporary'):
            with self.subTest(label=label):
                response = self.post('/admin/settings', {'group': 'employment_types', 'label': label})
                self.assertEqual(response.status_code, 400)
        self.assertEqual(set(self.active_types()), {'full_time', 'part_time', 'intern'})


class UpdatedSchemaMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='.tmp-migration-', dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / 'legacy.sqlite3'
        conn = sqlite3.connect(self.database)
        conn.row_factory = sqlite3.Row
        conn.executescript((Path(__file__).parent / 'fixtures/schema_v1.sql').read_text(encoding='utf-8'))
        stamp = '2026-11-26T00:00:00Z'
        conn.execute('INSERT INTO users(id,username,display_name,password_hash,role,created_at) VALUES(1,?,?,?,?,?)',
                     ('fictional-migration', 'Fictional Migration Administrator', 'fictional-unused-test-hash', 'admin', stamp))
        for group, code in [('departments', 'fictional-department'), ('positions', 'fictional-position'), ('statuses', 'active')]:
            conn.execute('INSERT INTO reference_values(group_name,code,label) VALUES(?,?,?)', (group, code, code))
        refs = {row['group_name']: row['id'] for row in conn.execute('SELECT * FROM reference_values')}
        conn.execute('''INSERT INTO staff(id,staff_id,staff_id_key,full_name,full_name_key,email,phone,department_id,position_id,status_id,start_date,created_at,updated_at,version)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                     ('11111111-1111-4111-8111-111111111111', 'FICTIONAL-MIGRATION-001', 'fictional-migration-001',
                      'Fictional Migration Person', 'fictional migration person', 'fictional.legacy@example.test',
                      '000-FICTIONAL', refs['departments'], refs['positions'], refs['statuses'], '2026-11-23', stamp, stamp, 9))
        conn.commit()
        self.before = dict(conn.execute('SELECT * FROM staff').fetchone())
        conn.close()

    def app(self):
        return create_app({'TESTING': True, 'DATABASE': str(self.database),
                           'SECRET_KEY': 'test-only-migration-key', 'CSRF_ENABLED': True, 'DEMO': False})

    @contextmanager
    def connect(self, path=None):
        connection = sqlite3.connect(path or self.database)
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def test_v1_upgrade_keeps_staff_identity_values_and_makes_a_pre_upgrade_backup(self):
        app = self.app()
        with app.app_context():
            init_db()
            init_db()
        with self.connect() as conn:
            conn.row_factory = sqlite3.Row
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 4)
            self.assertEqual(dict(conn.execute('SELECT * FROM staff').fetchone()), self.before)
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({'staff_details', 'staff_documents'}.issubset(tables))
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
        snapshots = []
        for candidate in Path(self.temp.name).rglob('*'):
            if candidate == self.database or not candidate.is_file():
                continue
            if candidate.read_bytes()[:16] == b'SQLite format 3\x00':
                with self.connect(candidate) as conn:
                    if conn.execute('PRAGMA user_version').fetchone()[0] == 1:
                        snapshots.append(candidate)
                        self.assertEqual(conn.execute('SELECT count(*) FROM staff').fetchone()[0], 1)
        self.assertEqual(len(snapshots), 1, 'Upgrade must retain one pre-v2 snapshot, not recreate it on every init')

    def test_future_schema_is_rejected_without_down_grading(self):
        with self.connect() as conn:
            conn.execute('PRAGMA user_version=999')
        with self.assertRaises(RuntimeError):
            self.app()
        with self.connect() as conn:
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 999)
            self.assertEqual(conn.execute('SELECT count(*) FROM staff').fetchone()[0], 1)

    def test_v1_migration_preserves_retired_employment_fk_without_guessing_full_time(self):
        with self.connect() as conn:
            retired = conn.execute("INSERT INTO reference_values(group_name,code,label,active) VALUES('employment_types','permanent','Permanent',1)").lastrowid
            conn.execute('UPDATE staff SET employment_type_id = ?', (retired,))
        self.app()
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT employment_type_id FROM staff').fetchone()[0], retired)
            self.assertEqual(conn.execute('SELECT code,active FROM reference_values WHERE id = ?', (retired,)).fetchone(), ('permanent', 0))
            active = {row[0] for row in conn.execute("SELECT code FROM reference_values WHERE group_name='employment_types' AND active=1")}
            self.assertEqual(active, {'full_time', 'part_time', 'intern'})


class MasterlistParserTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='.tmp-preview-', dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)

    def parse(self, filename):
        from masterlist import parse_masterlist
        return parse_masterlist(filename)

    def test_empty_two_level_merged_header_has_25_fields_and_no_employee_rows(self):
        source = Path(self.temp.name) / 'empty-masterlist.xlsx'
        synthetic_masterlist(source)
        report = self.parse(source)
        self.assertEqual(report['record_count'], 0)
        self.assertEqual(report['field_count'], 25)
        self.assertFalse(report['has_staff_id'])
        self.assertTrue(report['preview_only'])
        self.assertFalse(report['ready_for_import'])
        self.assertNotIn('records', report)

    def test_missing_staff_id_is_an_issue_and_report_has_no_personal_values(self):
        source = Path(self.temp.name) / 'fictional-missing-id.csv'
        name = 'Fictional PREVIEW NAME NEVER ECHO'
        email = 'fictional.preview.private.never.echo@example.test'
        source.write_text('Name,Personal Email\n' + name + ',' + email + '\n', encoding='utf-8')
        report = self.parse(source)
        self.assertEqual(report['record_count'], 1)
        self.assertFalse(report['has_staff_id'])
        self.assertTrue(any(issue.get('field') == 'Staff ID' and issue.get('row') == 2
                            and issue.get('code') == 'MISSING_REQUIRED_VALUE' for issue in report['issues']))
        serialized = json.dumps(report, ensure_ascii=False)
        self.assertNotIn(name, serialized)
        self.assertNotIn(email, serialized)
        self.assertNotIn('records', report)
        self.assertFalse(report['ready_for_import'])

    def test_unknown_headers_are_not_reflected_as_possible_personal_values(self):
        source = Path(self.temp.name) / 'fictional-unrecognized-header.csv'
        sentinel = 'FictionalSecretMisplacedEmployeeValueNeverEcho'
        source.write_text(sentinel + '\nFictional ignored value\n', encoding='utf-8')
        try:
            report = self.parse(source)
        except ValueError as error:
            self.assertNotIn(sentinel, str(error))
        else:
            self.assertNotIn(sentinel, json.dumps(report, ensure_ascii=False))

    def test_highly_compressed_xlsx_xml_is_rejected_before_parsing(self):
        source = Path(self.temp.name) / 'normal.xlsx'
        synthetic_masterlist(source)
        dangerous = Path(self.temp.name) / 'high-ratio.xlsx'
        with ZipFile(source) as original, ZipFile(dangerous, 'w', ZIP_DEFLATED) as target:
            for item in original.infolist():
                body = original.read(item.filename)
                if item.filename == 'xl/worksheets/sheet1.xml':
                    body = body.replace(b'</worksheet>', b'<!--' + b'x' * (2 * 1024 * 1024) + b'--></worksheet>')
                target.writestr(item.filename, body)
        with self.assertRaises(ValueError):
            self.parse(dangerous)

    def test_bzip2_and_lzma_workbook_entries_are_rejected(self):
        source = Path(self.temp.name) / 'normal-compression-fixture.xlsx'
        synthetic_masterlist(source)
        for compression in (ZIP_BZIP2, ZIP_LZMA):
            with self.subTest(compression=compression):
                unsupported = Path(self.temp.name) / f'unsupported-{compression}.xlsx'
                with ZipFile(source) as original, ZipFile(unsupported, 'w', compression=compression) as target:
                    for item in original.infolist():
                        target.writestr(item.filename, original.read(item.filename))
                with self.assertRaises(ValueError) as caught:
                    self.parse(unsupported)
                self.assertEqual(caught.exception.code, 'UNSUPPORTED_COMPRESSION')

    def test_cli_preview_does_not_create_database_or_echo_employee_values(self):
        source = Path(self.temp.name) / 'fictional-preview.csv'
        sentinel = 'Fictional CLI PRIVATE NAME NEVER ECHO'
        source.write_text('Staff ID,Name\nFICTIONAL-CLI-001,' + sentinel + '\n', encoding='utf-8')
        output = Path(self.temp.name) / 'report.json'
        database = Path(self.temp.name) / 'must-not-exist.sqlite3'
        env = os.environ.copy()
        env.update({'STAFF_DATABASE': str(database), 'STAFF_SECRET_KEY': 'test-only-cli-preview-secret'})
        result = subprocess.run([sys.executable, 'manage.py', 'preview-masterlist', '--source', str(source), '--output', str(output)],
                                cwd=ROOT, env=env, capture_output=True, text=True, timeout=40)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(database.exists(), 'A read-only preview must not initialize a database')
        self.assertTrue(output.exists())
        report = json.loads(output.read_text(encoding='utf-8'))
        self.assertEqual(report['record_count'], 1)
        self.assertFalse(report['ready_for_import'])
        self.assertNotIn(sentinel, output.read_text(encoding='utf-8') + result.stdout + result.stderr)


class MasterlistUploadTests(SystemTestCase):
    def test_large_valid_workbook_uses_memory_stream_instead_of_disk_spooling(self):
        source = Path(self.temp.name) / 'small-memory-fixture.xlsx'
        synthetic_masterlist(source)
        large = Path(self.temp.name) / 'large-memory-fixture.xlsx'
        with ZipFile(source) as original, ZipFile(large, 'w', compression=ZIP_STORED) as target:
            for item in original.infolist():
                body = original.read(item.filename)
                if item.filename == 'xl/worksheets/sheet1.xml':
                    body = body.replace(b'</worksheet>', b'<!--' + b'x' * (600 * 1024) + b'--></worksheet>')
                target.writestr(item.filename, body)
        self.assertGreater(large.stat().st_size, 500 * 1024)
        self.assertLess(large.stat().st_size, 2 * 1024 * 1024)
        observed_stream_types = []

        # Observe the configured Request's actual stream factory without
        # parsing request.files before the route-specific size limit is set.
        request_type = self.app.request_class
        original_stream_factory = request_type._get_file_stream

        def capture_upload_stream(request_object, *args, **kwargs):
            stream = original_stream_factory(request_object, *args, **kwargs)
            observed_stream_types.append(type(stream))
            return stream

        with patch.object(request_type, '_get_file_stream', capture_upload_stream):
            response = self.post('/admin/import-preview', {'file': (io.BytesIO(large.read_bytes()), 'fictional-large-memory.xlsx')}, content_type='multipart/form-data')
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertTrue(observed_stream_types)
        self.assertTrue(all(issubclass(stream_type, io.BytesIO) for stream_type in observed_stream_types))
        with self.db() as connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM staff').fetchone()[0], 0)

    def test_source_larger_than_two_mib_is_rejected_without_staff_writes(self):
        payload = b'Name\n' + b'x' * (2 * 1024 * 1024 + 1024)
        response = self.post('/admin/import-preview', {'file': (io.BytesIO(payload), 'fictional-oversized.csv')}, content_type='multipart/form-data')
        self.assertIn(response.status_code, (400, 413))
        with self.db() as connection:
            for table in ('staff', 'staff_details', 'staff_documents'):
                self.assertEqual(connection.execute('SELECT count(*) FROM ' + table).fetchone()[0], 0)

    def test_admin_xlsx_preview_accepts_a_workbook_larger_than_legacy_form_limit(self):
        source = Path(self.temp.name) / 'fictional-upload.xlsx'
        synthetic_masterlist(source)
        # A legal ZIP comment produces an attachment-sized workbook without
        # adding employee values or high-compression data to any worksheet.
        with ZipFile(source, 'a') as archive:
            archive.comment = b'fictional-size-padding-' + b'x' * (65535 - 23)
        self.assertGreater(source.stat().st_size, 65536)
        response = self.post('/admin/import-preview', {'file': (io.BytesIO(source.read_bytes()), 'fictional-upload.xlsx')}, content_type='multipart/form-data')
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        with self.db() as connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM staff').fetchone()[0], 0)

    def test_admin_csv_preview_has_no_values_and_does_not_add_staff(self):
        sentinel = 'Fictional UPLOAD PRIVATE NAME NEVER ECHO'
        payload = ('Name,Personal Email\n' + sentinel + ',fictional.upload.private@example.test\n').encode()
        response = self.post('/admin/import-preview', {'file': (io.BytesIO(payload), 'fictional.csv')}, content_type='multipart/form-data')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(sentinel, response.get_data(as_text=True))
        self.assertNotIn('fictional.upload.private@example.test', response.get_data(as_text=True))
        with self.db() as connection:
            for table in ('staff', 'staff_details', 'staff_documents'):
                self.assertEqual(connection.execute('SELECT count(*) FROM ' + table).fetchone()[0], 0)

    def test_missing_file_bad_xlsx_and_missing_csrf_are_rejected(self):
        self.assertEqual(self.post('/admin/import-preview').status_code, 400)
        bad = self.post('/admin/import-preview', {'file': (io.BytesIO(b'not a zip workbook'), 'fictional.xlsx')}, content_type='multipart/form-data')
        self.assertEqual(bad.status_code, 400)
        csrf = self.client.post('/admin/import-preview', data={'file': (io.BytesIO(b'Name\n'), 'fictional.csv')}, content_type='multipart/form-data')
        self.assertEqual(csrf.status_code, 400)

    def test_viewer_is_denied_and_hr_can_use_read_only_preview(self):
        for role in ('viewer', 'hr'):
            self.create_user('preview-' + role, role)
            user = self.login('preview-' + role, client=self.app.test_client())
            expected = 403 if role == 'viewer' else 200
            self.assertEqual(user.get('/admin/import-preview').status_code, expected, role)
            token = self.csrf('/staff', user)
            response = user.post('/admin/import-preview', data={'csrf_token': token, 'file': (io.BytesIO(b'Name\n'), 'fictional.csv')}, content_type='multipart/form-data')
            self.assertEqual(response.status_code, expected, role)


if __name__ == '__main__':
    unittest.main()
