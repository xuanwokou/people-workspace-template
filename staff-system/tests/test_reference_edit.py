"""Reference edit/delete and restart regressions; disposable fictional DBs only.

Run from staff-system: python -m unittest tests.test_reference_edit -v
"""
import hashlib
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlparse
from unittest.mock import patch

from app import create_app
from db import init_db, now
from tests.test_system import FormParser, SystemTestCase


SETTINGS = '/admin/settings'


class ReferenceEditTests(SystemTestCase):
    def setUp(self):
        super().setUp()
        self.target = self.reference(group='departments', code='operations')

    def reference(self, ref_id=None, *, group=None, code=None, label=None):
        with self.db() as conn:
            if ref_id is not None:
                row = conn.execute('SELECT * FROM reference_values WHERE id=?', (ref_id,)).fetchone()
            elif code is not None:
                row = conn.execute('SELECT * FROM reference_values WHERE group_name=? AND code=?', (group, code)).fetchone()
            else:
                row = conn.execute('SELECT * FROM reference_values WHERE group_name=? AND label=?', (group, label)).fetchone()
        return dict(row) if row else None

    def custom_reference(self, *, group='locations', code='fictional_custom', label='Fictional Custom Reference'):
        with self.db() as conn:
            cursor = conn.execute('INSERT INTO reference_values(group_name,code,label,active) VALUES(?,?,?,1)',
                                  (group, code, label))
            ref_id = cursor.lastrowid
        return self.reference(ref_id)

    def path(self, reference=None, action='edit'):
        return SETTINGS + '/' + str((reference or self.target)['id']) + '/' + action

    def controls(self, reference=None, *, action='edit', client=None):
        client = client or self.client
        response = client.get(self.path(reference, action))
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        values = FormParser(response.get_data(as_text=True)).inputs
        self.assertTrue(values.get('csrf_token'))
        self.assertTrue(values.get('edit_token'))
        return values

    def save(self, reference=None, *, label=None, active=None, controls=None, extra=None):
        reference = reference or self.target
        controls = controls or self.controls(reference)
        data = dict(label=reference['label'] if label is None else label,
                    active=str(reference['active']) if active is None else active,
                    csrf_token=controls['csrf_token'], edit_token=controls['edit_token'])
        data.update(extra or {})
        return self.client.post(self.path(reference), data=data)

    def delete(self, reference=None, *, controls=None):
        reference = reference or self.target
        controls = controls or self.controls(reference, action='delete')
        return self.client.post(self.path(reference, 'delete'),
            data={'csrf_token': controls['csrf_token'], 'edit_token': controls['edit_token']})

    def assert_redirect(self, response):
        self.assertIn(response.status_code, (302, 303), response.get_data(as_text=True))
        self.assertEqual(urlparse(response.headers['Location']).path, SETTINGS)

    def audits(self, action):
        with self.db() as conn:
            return [dict(row) for row in conn.execute('SELECT * FROM audit_events WHERE action=? ORDER BY id', (action,))]

    def all_references(self):
        with self.db() as conn:
            return [dict(row) for row in conn.execute('SELECT * FROM reference_values ORDER BY id')]

    def restart_and_check(self, expected):
        with self.app.app_context():
            init_db()
        self.assertEqual(self.all_references(), expected)
        fresh = create_app(dict(TESTING=True, DATABASE=self.database,
            SECRET_KEY='test-only-disposable-key-not-for-deployment', CSRF_ENABLED=True, DEMO=False))
        with fresh.app_context():
            init_db()
        self.assertEqual(self.all_references(), expected)

    def staff_row(self, path):
        with self.db() as conn:
            return dict(conn.execute('SELECT * FROM staff WHERE id=?', (path.rsplit('/', 1)[1],)).fetchone())

    def test_admin_form_exposes_label_active_and_signed_token(self):
        response = self.client.get(self.path())
        self.assertEqual(response.status_code, 200)
        form = FormParser(response.get_data(as_text=True))
        self.assertEqual(form.inputs.get('label'), self.target['label'])
        self.assertTrue(form.inputs.get('edit_token'))
        self.assertTrue(form.inputs.get('csrf_token'))
        self.assertTrue({'0', '1'}.issubset(form.selects.get('active', [])))
        self.assertEqual(self.audits('reference_updated'), [])

    def test_hr_and_viewer_cannot_get_or_post_either_operation(self):
        before = self.reference(self.target['id'])
        for username, role in (('referencehr', 'hr'), ('referenceviewer', 'viewer')):
            self.create_user(username, role)
            client = self.app.test_client()
            self.login(username, client=client)
            csrf = self.csrf('/staff', client=client)
            for action in ('edit', 'delete'):
                self.assertEqual(client.get(self.path(action=action)).status_code, 403)
                response = client.post(self.path(action=action), data=dict(csrf_token=csrf,
                    edit_token='invalid', label='Fictional forbidden rename', active='0'))
                self.assertEqual(response.status_code, 403)
        self.assertEqual(self.reference(self.target['id']), before)
        self.assertEqual(self.audits('reference_updated'), [])
        self.assertEqual(self.audits('reference_deleted'), [])

    def test_edit_and_delete_require_csrf(self):
        before = self.reference(self.target['id'])
        for action in ('edit', 'delete'):
            controls = self.controls(action=action)
            for csrf in (None, 'invalid-csrf'):
                data = dict(edit_token=controls['edit_token'], label='Fictional forbidden rename', active='0')
                if csrf is not None:
                    data['csrf_token'] = csrf
                self.assertIn(self.client.post(self.path(action=action), data=data).status_code, (400, 403))
        self.assertEqual(self.reference(self.target['id']), before)

    def test_missing_or_tampered_token_is_conflict_for_edit_and_delete(self):
        before = self.reference(self.target['id'])
        for action in ('edit', 'delete'):
            controls = self.controls(action=action)
            token = controls['edit_token']
            tampered = ('A' if token[0] != 'A' else 'B') + token[1:]
            for supplied in (None, tampered):
                data = dict(csrf_token=controls['csrf_token'], label='Fictional forbidden rename', active='0')
                if supplied is not None:
                    data['edit_token'] = supplied
                self.assertEqual(self.client.post(self.path(action=action), data=data).status_code, 409)
        self.assertEqual(self.reference(self.target['id']), before)
        self.assertEqual(self.audits('reference_updated'), [])
        self.assertEqual(self.audits('reference_deleted'), [])

    def test_tokens_cannot_be_replayed_between_edit_and_delete(self):
        before = self.reference(self.target['id'])
        edit = self.controls()
        delete = self.controls(action='delete')
        response = self.client.post(self.path(action='delete'), data={
            'csrf_token': edit['csrf_token'], 'edit_token': edit['edit_token']})
        self.assertEqual(response.status_code, 409)
        response = self.save(controls=delete, label='Fictional cross-action attempt')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.reference(self.target['id']), before)

    def test_stale_edit_and_stale_delete_confirmation_cannot_overwrite_new_values(self):
        stale_edit = self.controls()
        stale_delete = self.controls(action='delete')
        self.assert_redirect(self.save(label='Fictional latest reference label'))
        saved = self.reference(self.target['id'])
        self.assertEqual(self.save(label='Fictional stale overwrite', controls=stale_edit).status_code, 409)
        self.assertEqual(self.delete(controls=stale_delete).status_code, 409)
        self.assertEqual(self.reference(self.target['id']), saved)
        self.assertEqual(len(self.audits('reference_updated')), 1)
        self.assertEqual(self.audits('reference_deleted'), [])

    def test_reference_tokens_are_bound_to_a_specific_row(self):
        other = self.custom_reference(group='departments')
        before = self.reference(other['id'])
        self.assertEqual(self.save(other, controls=self.controls(), label='Fictional cross-row attempt').status_code, 409)
        self.assertEqual(self.delete(other, controls=self.controls(action='delete')).status_code, 409)
        self.assertEqual(self.reference(other['id']), before)

    def test_rename_used_department_preserves_staff_uuid_foreign_keys_and_updates_api_label(self):
        path, _ = self.create_staff(department_id=str(self.target['id']))
        before = self.staff_row(path)
        new_label = 'Fictional Renamed Operations'
        self.assert_redirect(self.save(label=new_label))
        after = self.reference(self.target['id'])
        for field in ('id', 'group_name', 'code'):
            self.assertEqual(after[field], self.target[field])
        self.assertEqual(after['label'], new_label)
        self.assertEqual(self.staff_row(path), before)
        api_token = 'staff_fictional_reference_api_token'
        with self.db() as conn:
            actor = conn.execute("SELECT id FROM users WHERE username='testadmin'").fetchone()[0]
            conn.execute('INSERT INTO api_tokens(name,token_hash,created_by,created_at,expires_at) VALUES(?,?,?,?,?)',
                ('Fictional Reference API', hashlib.sha256(api_token.encode()).hexdigest(), actor, now(), '2099-01-01T00:00:00Z'))
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
        response = self.client.get('/api/v1/staff/' + before['id'], headers={'Authorization': 'Bearer ' + api_token})
        self.assertEqual(response.status_code, 200)
        data = response.get_json()['data']
        self.assertEqual(data['id'], before['id'])
        self.assertEqual(data['department_id'], before['department_id'])
        self.assertEqual(data['department'], new_label)
        audits = self.audits('reference_updated')
        self.assertEqual(len(audits), 1)
        changes = json.loads(audits[0]['changes_json'])
        self.assertEqual(changes['reference_id'], self.target['id'])
        self.assertEqual(changes['group'], 'departments')
        self.assertEqual(changes['label']['before'], self.target['label'])
        self.assertEqual(changes['label']['after'], new_label)

    def test_used_reference_can_be_deactivated_without_modifying_existing_staff(self):
        path, _ = self.create_staff(department_id=str(self.target['id']))
        before = self.staff_row(path)
        self.assert_redirect(self.save(active='0'))
        self.assertEqual(self.reference(self.target['id'])['active'], 0)
        self.assertEqual(self.staff_row(path), before)
        new_staff = self.staff_data(department_id=str(self.target['id']))
        self.assertEqual(self.post('/staff/new', new_staff).status_code, 400)
        self.assertEqual(self.staff_row(path), before)

    def test_posted_group_code_and_id_cannot_change_identity(self):
        self.assert_redirect(self.save(label='Fictional Immutable Identity Rename',
            extra={'group': 'positions', 'group_name': 'positions', 'code': 'forged-code', 'id': '999999'}))
        after = self.reference(self.target['id'])
        for field in ('id', 'group_name', 'code'):
            self.assertEqual(after[field], self.target[field])

    def test_invalid_label_and_active_values_do_not_modify_the_reference(self):
        before = self.reference(self.target['id'])
        for label in ('', '   ', 'X' * 101, 'Fictional\x00invalid'):
            self.assertEqual(self.save(label=label).status_code, 400)
        for active in ('', '2', 'true', 'False'):
            self.assertEqual(self.save(active=active).status_code, 400)
        self.assertEqual(self.reference(self.target['id']), before)
        self.assertEqual(self.audits('reference_updated'), [])

    def test_nfkc_casefold_duplicate_label_is_rejected(self):
        before = self.reference(self.target['id'])
        self.assertEqual(self.save(label='  ＦＩＮＡＮＣＥ  ').status_code, 400)
        self.assertEqual(self.reference(self.target['id']), before)

    def test_label_cannot_collide_with_another_reference_code(self):
        self.custom_reference(group='departments', code='fictional_unique_code', label='Fictional Different Label')
        before = self.reference(self.target['id'])
        self.assertEqual(self.save(label='ＦＩＣＴＩＯＮＡＬ＿ＵＮＩＱＵＥ＿ＣＯＤＥ').status_code, 400)
        self.assertEqual(self.reference(self.target['id']), before)

    def test_no_op_save_has_no_reference_update_audit(self):
        before = self.reference(self.target['id'])
        self.assert_redirect(self.save())
        self.assertEqual(self.reference(self.target['id']), before)
        self.assertEqual(self.audits('reference_updated'), [])

    def test_unused_reference_requires_confirmation_and_is_physically_deleted(self):
        target = self.custom_reference()
        response = self.client.get(self.path(target, 'delete'))
        self.assertEqual(response.status_code, 200)
        self.assertIn(target['label'], response.get_data(as_text=True))
        self.assertIsNotNone(self.reference(target['id']))
        self.assertEqual(self.audits('reference_deleted'), [])
        self.assert_redirect(self.delete(target))
        self.assertIsNone(self.reference(target['id']))
        audits = self.audits('reference_deleted')
        self.assertEqual(len(audits), 1)
        changes = json.loads(audits[0]['changes_json'])
        self.assertEqual(changes['reference_id'], target['id'])
        self.assertEqual(changes['group'], target['group_name'])
        self.assertEqual(changes['code'], target['code'])

    def test_used_department_position_location_and_status_cannot_be_deleted(self):
        refs = {'department_id': self.target,
                'position_id': self.reference(group='positions', code='coordinator'),
                'location_id': self.reference(group='locations', code='office'),
                'status_id': self.reference(group='statuses', code='active')}
        path, _ = self.create_staff(**{field: str(row['id']) for field, row in refs.items()})
        before = self.staff_row(path)
        for reference in refs.values():
            controls = self.controls(reference, action='delete')
            self.assertEqual(self.delete(reference, controls=controls).status_code, 409)
            self.assertEqual(self.reference(reference['id']), reference)
        self.assertEqual(self.staff_row(path), before)
        self.assertEqual(self.audits('reference_deleted'), [])
        with self.db() as conn:
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_new_staff_assignment_after_delete_confirmation_blocks_delete_atomically(self):
        target = self.custom_reference()
        controls = self.controls(target, action='delete')
        path, _ = self.create_staff(location_id=str(target['id']))
        before = self.staff_row(path)
        self.assertEqual(self.delete(target, controls=controls).status_code, 409)
        self.assertEqual(self.reference(target['id']), target)
        self.assertEqual(self.staff_row(path), before)
        self.assertEqual(self.audits('reference_deleted'), [])

    def test_default_source_and_custom_rename_deactivation_survive_init_and_restart(self):
        source = self.reference(group='departments', label='Engineering')
        custom = self.custom_reference()
        for index, reference in enumerate((self.target, source, custom)):
            self.assert_redirect(self.save(reference, label='Fictional Persisted Rename ' + str(index), active='0'))
        self.restart_and_check(self.all_references())
        for reference in (self.target, source, custom):
            row = self.reference(reference['id'])
            self.assertEqual(row['active'], 0)
            self.assertEqual(row['code'], reference['code'])

    def test_default_source_and_custom_deletions_are_not_resurrected_on_restart(self):
        source = self.reference(group='departments', label='Engineering')
        custom = self.custom_reference()
        for reference in (self.target, source, custom):
            self.assert_redirect(self.delete(reference))
        self.restart_and_check(self.all_references())
        for reference in (self.target, source, custom):
            self.assertIsNone(self.reference(reference['id']))
        self.assertEqual(len(self.audits('reference_deleted')), 3)

    def test_all_employment_types_are_readonly_for_both_operations(self):
        with self.db() as conn:
            types = [dict(row) for row in conn.execute("SELECT * FROM reference_values WHERE group_name='employment_types'")]
        before = self.all_references()
        csrf = self.csrf(SETTINGS)
        for reference in types:
            for action in ('edit', 'delete'):
                self.assertEqual(self.client.get(self.path(reference, action)).status_code, 400)
                response = self.client.post(self.path(reference, action), data=dict(csrf_token=csrf,
                    edit_token='invalid', label='Fictional forbidden employment rename', active='0'))
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.all_references(), before)
        self.assertEqual(self.audits('reference_updated'), [])
        self.assertEqual(self.audits('reference_deleted'), [])

    def test_unsupported_legacy_employment_type_stays_inactive_after_restart(self):
        legacy = self.custom_reference(group='employment_types', code='permanent', label='Permanent')
        with self.app.app_context():
            init_db()
        self.assertEqual(self.reference(legacy['id'])['active'], 0)
        self.restart_and_check(self.all_references())
        row = self.reference(legacy['id'])
        self.assertEqual(row['active'], 0)
        self.assertEqual(row['code'], 'permanent')
        with self.db() as conn:
            active = conn.execute("SELECT code FROM reference_values WHERE group_name='employment_types' AND active=1").fetchall()
        self.assertEqual({row[0] for row in active}, {'full_time', 'part_time', 'intern'})

    def test_missing_reference_get_and_post_are_404(self):
        csrf = self.csrf(SETTINGS)
        for action in ('edit', 'delete'):
            path = SETTINGS + '/999999/' + action
            self.assertEqual(self.client.get(path).status_code, 404)
            self.assertEqual(self.client.post(path, data=dict(csrf_token=csrf, edit_token='invalid',
                label='Fictional missing reference', active='1')).status_code, 404)

    def test_initial_and_version_one_databases_still_receive_required_seed_references(self):
        # The main fixture proves initial seed behavior; this separate v1 DB
        # proves the existing additive migration path still seeds once.
        self.assertIsNotNone(self.reference(group='departments', code='operations'))
        self.assertIsNotNone(self.reference(group='departments', label='Engineering'))
        legacy_path = Path(self.temp.name) / 'legacy-v1.sqlite3'
        conn = sqlite3.connect(legacy_path)
        try:
            fixture = Path(__file__).parent / 'fixtures/schema_v1.sql'
            conn.executescript(fixture.read_text(encoding='utf-8'))
            conn.execute("INSERT INTO reference_values(group_name,code,label,active) VALUES('employment_types','permanent','Permanent',1)")
            conn.commit()
        finally:
            conn.close()
        create_app(dict(TESTING=True, DATABASE=str(legacy_path),
            SECRET_KEY='fictional-v1-reference-migration-test-key', CSRF_ENABLED=True, DEMO=False))
        conn = sqlite3.connect(legacy_path)
        try:
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 4)
            self.assertEqual(conn.execute("SELECT count(*) FROM reference_values WHERE group_name='departments' AND code='operations'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM reference_values WHERE group_name='departments' AND label='Engineering'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT active FROM reference_values WHERE code='permanent'").fetchone()[0], 0)
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
        finally:
            conn.close()

    def test_highest_deleted_id_is_never_reused_even_after_restart(self):
        highest = self.custom_reference(code='fictional_highest', label='Fictional Highest Reference')
        previous_id = highest['id']
        for index in range(2):
            self.assert_redirect(self.delete(highest))
            self.restart_and_check(self.all_references())
            label = 'Fictional Replacement Reference ' + str(index)
            response = self.post(SETTINGS, {'group': 'locations', 'label': label})
            self.assert_redirect(response)
            replacement = self.reference(group='locations', label=label)
            self.assertGreater(replacement['id'], previous_id)
            previous_id = replacement['id']
            highest = replacement

    def test_legacy_v2_upgrade_preserves_staff_foreign_keys_and_backs_up_before_rebuild(self):
        path, _ = self.create_staff(department_id=str(self.target['id']))
        original_staff = self.staff_row(path)
        tables = ('users', 'reference_values', 'staff', 'staff_details', 'staff_documents',
                  'employment_history', 'audit_events', 'api_tokens', 'login_attempts')
        with self.db() as conn:
            captured = {table: [dict(row) for row in conn.execute('SELECT * FROM ' + table)] for table in tables}
        source_ref = self.reference(group='departments', label='Engineering')
        for row in captured['reference_values']:
            if row['id'] == self.target['id']:
                row['label'], row['active'] = 'Fictional Legacy Renamed Operations', 0
        captured['reference_values'] = [row for row in captured['reference_values'] if row['id'] != source_ref['id']]
        legacy_path = Path(self.temp.name) / 'legacy-v2.sqlite3'
        # Reproduce the v2 identity allocation while retaining the complete
        # current column layout and the fixture's existing staff references.
        schema = (Path(__file__).resolve().parents[1] / 'schema.sql').read_text(encoding='utf-8')
        schema = schema.replace('PRIMARY KEY AUTOINCREMENT', 'PRIMARY KEY')
        conn = sqlite3.connect(legacy_path)
        try:
            conn.executescript(schema)
            conn.execute('PRAGMA foreign_keys=ON')
            for table in tables:
                for row in captured[table]:
                    columns = list(row)
                    conn.execute('INSERT INTO ' + table + '(' + ','.join(columns) + ') VALUES(' +
                                 ','.join('?' for _ in columns) + ')', [row[column] for column in columns])
            conn.execute('PRAGMA user_version=2')
            conn.commit()
            old_table_sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='reference_values'").fetchone()[0]
            self.assertNotIn('AUTOINCREMENT', old_table_sql.upper())
        finally:
            conn.close()
        create_app(dict(TESTING=True, DATABASE=str(legacy_path),
            SECRET_KEY='fictional-v2-reference-migration-test-key', CSRF_ENABLED=True, DEMO=False))
        conn = sqlite3.connect(legacy_path)
        conn.row_factory = sqlite3.Row
        try:
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 4)
            table_sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='reference_values'").fetchone()[0]
            self.assertIn('AUTOINCREMENT', table_sql.upper())
            self.assertEqual(dict(conn.execute('SELECT * FROM staff WHERE id=?', (original_staff['id'],)).fetchone()), original_staff)
            migrated = [dict(row) for row in conn.execute('SELECT * FROM reference_values ORDER BY id')]
            self.assertEqual(migrated, sorted(captured['reference_values'], key=lambda row: row['id']))
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        finally:
            conn.close()
        backups = list((legacy_path.parent / 'backups').glob('*.sqlite3'))
        self.assertTrue(backups, 'The v2 reference rebuild did not create a pre-upgrade backup.')
        for backup in backups:
            saved = sqlite3.connect(backup.resolve().as_uri() + '?mode=ro', uri=True)
            saved.row_factory = sqlite3.Row
            try:
                self.assertEqual(saved.execute('PRAGMA user_version').fetchone()[0], 2)
                self.assertEqual(saved.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                self.assertEqual(dict(saved.execute('SELECT * FROM staff WHERE id=?', (original_staff['id'],)).fetchone()), original_staff)
            finally:
                saved.close()

    def test_seed_failure_rolls_back_version_and_partial_rows_then_reopens_safely(self):
        database = Path(self.temp.name) / 'failed-seed.sqlite3'
        connection = sqlite3.connect(database)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')

        class FailSecondSeed:
            def __init__(self, wrapped):
                self.wrapped = wrapped
                self.seed_calls = 0
                self.injected = False

            def __getattr__(self, name):
                return getattr(self.wrapped, name)

            def _invoke(self, method, sql, *args, **kwargs):
                if 'INSERT' in sql.upper() and 'REFERENCE_VALUES' in sql.upper():
                    self.seed_calls += 1
                    if self.seed_calls == 2:
                        self.injected = True
                        raise sqlite3.OperationalError('Fictional reference seed failure')
                return getattr(self.wrapped, method)(sql, *args, **kwargs)

            def execute(self, sql, *args, **kwargs):
                return self._invoke('execute', sql, *args, **kwargs)

            def executemany(self, sql, *args, **kwargs):
                return self._invoke('executemany', sql, *args, **kwargs)

            def __enter__(self):
                self.wrapped.__enter__()
                return self

            def __exit__(self, *args):
                return self.wrapped.__exit__(*args)

        proxy = FailSecondSeed(connection)
        config = dict(TESTING=True, DATABASE=str(database),
            SECRET_KEY='fictional-reference-seed-rollback-test-key', CSRF_ENABLED=True, DEMO=False)
        try:
            with patch('db.get_db', return_value=proxy):
                with self.assertRaises((sqlite3.Error, RuntimeError)):
                    create_app(config)
            self.assertTrue(proxy.injected, 'Seed failure was not injected at the intended point.')
        finally:
            connection.close()
        conn = sqlite3.connect(database)
        try:
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 0)
            has_references = conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='reference_values'").fetchone()[0]
            if has_references:
                self.assertEqual(conn.execute('SELECT count(*) FROM reference_values').fetchone()[0], 0)
        finally:
            conn.close()
        create_app(config)
        conn = sqlite3.connect(database)
        try:
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 4)
            self.assertEqual(conn.execute("SELECT count(*) FROM reference_values WHERE group_name='departments' AND code='operations'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM reference_values WHERE group_name='departments' AND label='Engineering'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM reference_values WHERE group_name='employment_types' AND active=1").fetchone()[0], 3)
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
        finally:
            conn.close()
