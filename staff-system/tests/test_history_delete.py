"""Isolated soft-delete/restore regressions; every record is fictional.

Run from staff-system: python -m unittest tests.test_history_delete -v
"""
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlparse
import uuid

from flask import template_rendered
from app import create_app
from tests.test_system import FormParser, SystemTestCase


class HistoryDeleteTests(SystemTestCase):
    def setUp(self):
        super().setUp()
        self.staff_path, _ = self.create_staff(job_level='Officer',
            current_address='Fictional preserved history-deletion profile',
            doc_code_of_conduct_status='received',
            doc_code_of_conduct_url='https://files.example.test/file/d/fictional-history-document/view')
        self.staff_uuid = self.staff_path.rsplit('/', 1)[1]
        self.initial = dict(change_type='note', effective_date='2026-11-24',
                            description='Fictional confidential history deletion sentinel')
        self.history_id = self.add_history(self.initial)
        with self.db() as conn:
            conn.execute('UPDATE employment_history SET created_at=? WHERE id=?',
                         ('2020-01-02T03:04:05Z', self.history_id))

    def add_history(self, values):
        response = self.post(self.staff_path + '/history', values, form_path=self.staff_path)
        self.assertIn(response.status_code, (302, 303), response.get_data(as_text=True))
        with self.db() as conn:
            return conn.execute('SELECT max(id) FROM employment_history WHERE staff_id=?',
                                (self.staff_uuid,)).fetchone()[0]

    def row(self, history_id=None):
        with self.db() as conn:
            row = conn.execute('SELECT * FROM employment_history WHERE id=?',
                               (history_id or self.history_id,)).fetchone()
        return dict(row) if row else None

    def other_state(self):
        with self.db() as conn:
            state = {table: [dict(row) for row in conn.execute('SELECT * FROM ' + table + ' ORDER BY 1')]
                     for table in ('staff', 'staff_details', 'staff_documents', 'reference_values')}
            state['other_history'] = [dict(row) for row in conn.execute(
                'SELECT * FROM employment_history WHERE id<>? ORDER BY id', (self.history_id,))]
        return state

    def audits(self, action):
        with self.db() as conn:
            return [dict(row) for row in conn.execute('SELECT * FROM audit_events WHERE action=? ORDER BY id', (action,))]

    def path(self, action, history_id=None, staff_path=None):
        return (staff_path or self.staff_path) + '/history/' + str(history_id or self.history_id) + '/' + action

    def confirmation(self, action, *, history_id=None, client=None):
        client = client or self.client
        response = client.get(self.path(action, history_id))
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        controls = FormParser(response.get_data(as_text=True)).inputs
        self.assertTrue(controls.get('action_token'))
        self.assertTrue(controls.get('csrf_token'))
        return controls

    def action(self, action, *, controls=None, history_id=None, staff_path=None, client=None):
        client = client or self.client
        controls = controls or self.confirmation(action, history_id=history_id, client=client)
        return client.post(self.path(action, history_id, staff_path), data={
            'csrf_token': controls['csrf_token'], 'action_token': controls['action_token']})

    def assert_saved(self, response):
        self.assertIn(response.status_code, (302, 303), response.get_data(as_text=True))
        self.assertEqual(urlparse(response.headers['Location']).path, self.staff_path)

    def assert_conflict(self, response):
        self.assertEqual(response.status_code, 409, response.get_data(as_text=True))
        self.assertFalse(FormParser(response.get_data(as_text=True)).inputs.get('action_token'))

    def assert_original_metadata(self, before, after):
        for field in ('id', 'staff_id', 'change_type', 'effective_date', 'description', 'created_at', 'created_by'):
            self.assertEqual(after[field], before[field], field)

    def assert_safe_audit(self, action, count=1):
        audits = self.audits(action)
        self.assertEqual(len(audits), count)
        for audit in audits:
            metadata = json.loads(audit['changes_json'])
            self.assertEqual(metadata['history_id'], self.history_id)
            self.assertNotIn(self.initial['description'], json.dumps(metadata))
        return audits

    def test_confirmation_gets_do_not_mutate_entry_profile_or_audits(self):
        before, others = self.row(), self.other_state()
        self.confirmation('delete')
        self.assertEqual(self.row(), before)
        self.assertEqual(self.other_state(), others)
        self.assertEqual(self.audits('employment_history_deleted'), [])
        self.assert_saved(self.action('delete'))
        deleted, others = self.row(), self.other_state()
        self.confirmation('restore')
        self.assertEqual(self.row(), deleted)
        self.assertEqual(self.other_state(), others)
        self.assertEqual(self.audits('employment_history_restored'), [])

    def test_soft_delete_preserves_physical_row_creator_profile_and_other_entries(self):
        self.add_history(dict(self.initial, description='Fictional independent history note'))
        before, others = self.row(), self.other_state()
        self.assertEqual(before['version'], 1)
        self.assert_saved(self.action('delete'))
        after = self.row()
        self.assertIsNotNone(after)
        self.assert_original_metadata(before, after)
        self.assertTrue(after['deleted_at'])
        self.assertEqual(after['deleted_by'], before['created_by'])
        self.assertEqual(after['version'], before['version'] + 1)
        self.assertEqual(self.other_state(), others)
        self.assert_safe_audit('employment_history_deleted')
        with self.db() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM employment_history').fetchone()[0], 2)
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_restore_clears_deletion_metadata_increments_version_and_keeps_original_content(self):
        original = self.row()
        self.assert_saved(self.action('delete'))
        deleted, others = self.row(), self.other_state()
        self.assert_saved(self.action('restore'))
        restored = self.row()
        self.assert_original_metadata(original, restored)
        self.assertIsNone(restored['deleted_at'])
        self.assertIsNone(restored['deleted_by'])
        self.assertEqual(restored['version'], deleted['version'] + 1)
        self.assertEqual(self.other_state(), others)
        self.assert_safe_audit('employment_history_deleted')
        self.assert_safe_audit('employment_history_restored')

    def test_hr_may_delete_and_restore_without_becoming_original_creator(self):
        hr_id = self.create_user('historydeletehr', 'hr')
        hr = self.app.test_client()
        self.login('historydeletehr', client=hr)
        original = self.row()
        self.assertNotEqual(original['created_by'], hr_id)
        self.assert_saved(self.action('delete', client=hr))
        self.assertEqual(self.row()['deleted_by'], hr_id)
        self.assertEqual(self.row()['created_by'], original['created_by'])
        self.assertEqual(self.assert_safe_audit('employment_history_deleted')[0]['actor_id'], hr_id)
        self.assert_saved(self.action('restore', client=hr))
        self.assert_original_metadata(original, self.row())
        self.assertEqual(self.assert_safe_audit('employment_history_restored')[0]['actor_id'], hr_id)

    def test_viewer_cannot_get_or_post_actions_or_see_active_or_deleted_history(self):
        self.create_user('historydeleteviewer', 'viewer')
        viewer = self.app.test_client()
        self.login('historydeleteviewer', client=viewer)
        csrf = self.csrf('/staff', client=viewer)
        for deleted in (False, True):
            if deleted:
                self.assert_saved(self.action('delete'))
            before = self.row()
            for action in ('delete', 'restore'):
                self.assertEqual(viewer.get(self.path(action)).status_code, 403)
                self.assertEqual(viewer.post(self.path(action), data={
                    'csrf_token': csrf, 'action_token': 'invalid'}).status_code, 403)
            response = viewer.get(self.staff_path)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(self.initial['description'], response.get_data(as_text=True))
            self.assertEqual(self.row(), before)
        self.assertEqual(len(self.audits('employment_history_deleted')), 1)
        self.assertEqual(self.audits('employment_history_restored'), [])

    def test_csrf_is_required_for_both_actions_without_changing_state(self):
        for action in ('delete', 'restore'):
            if action == 'restore':
                self.assert_saved(self.action('delete'))
            controls = self.confirmation(action)
            before = self.row()
            for csrf in (None, 'invalid-csrf-token'):
                data = {'action_token': controls['action_token']}
                if csrf is not None:
                    data['csrf_token'] = csrf
                self.assertIn(self.client.post(self.path(action), data=data).status_code, (400, 403))
                self.assertEqual(self.row(), before)

    def test_missing_or_tampered_action_tokens_conflict_and_require_reload(self):
        for action in ('delete', 'restore'):
            if action == 'restore':
                self.assert_saved(self.action('delete'))
            controls = self.confirmation(action)
            token = controls['action_token']
            tampered = ('A' if token[0] != 'A' else 'B') + token[1:]
            before = self.row()
            for supplied in (None, tampered):
                data = {'csrf_token': controls['csrf_token']}
                if supplied is not None:
                    data['action_token'] = supplied
                self.assert_conflict(self.client.post(self.path(action), data=data))
                self.assertEqual(self.row(), before)

    def test_missing_wrong_staff_and_ineligible_action_rows_are_404(self):
        other_staff, _ = self.create_staff()
        controls = self.confirmation('delete')
        missing_staff = '/staff/' + str(uuid.uuid4())
        for action in ('delete', 'restore'):
            for path in (self.path(action, 999999), self.path(action, staff_path=missing_staff),
                         self.path(action, staff_path=other_staff)):
                self.assertEqual(self.client.get(path).status_code, 404)
                self.assertEqual(self.client.post(path, data={
                    'csrf_token': controls['csrf_token'], 'action_token': controls['action_token']}).status_code, 404)
        self.assertEqual(self.client.get(self.path('restore')).status_code, 404)
        self.assert_saved(self.action('delete', controls=controls))
        self.assertEqual(self.client.get(self.path('delete')).status_code, 404)

    def test_tokens_cannot_cross_rows_or_edit_delete_action_purposes(self):
        second_id = self.add_history(self.initial)
        controls = self.confirmation('delete')
        self.assert_conflict(self.action('delete', controls=controls, history_id=second_id))
        edit_path = self.path('edit')
        edit = FormParser(self.client.get(edit_path).get_data(as_text=True)).inputs
        self.assertTrue(edit.get('edit_token'))
        self.assert_conflict(self.client.post(self.path('delete'), data={
            'csrf_token': edit['csrf_token'], 'action_token': edit['edit_token']}))
        response = self.client.post(edit_path, data={**self.initial,
            'csrf_token': controls['csrf_token'], 'edit_token': controls['action_token']})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.row()['version'], 1)
        self.assertEqual(self.row(second_id)['version'], 1)
        self.assertEqual(self.audits('employment_history_deleted'), [])

    def test_old_delete_edit_and_restore_tokens_cannot_affect_a_later_lifecycle(self):
        original = self.row()
        old_delete = self.confirmation('delete')
        old_edit = FormParser(self.client.get(self.path('edit')).get_data(as_text=True)).inputs
        self.assert_saved(self.action('delete', controls=old_delete))
        old_restore = self.confirmation('restore')
        self.assert_saved(self.action('restore', controls=old_restore))
        restored = self.row()
        self.assertEqual(restored['version'], original['version'] + 2)
        self.assert_original_metadata(original, restored)
        self.assert_conflict(self.action('delete', controls=old_delete))
        response = self.client.post(self.path('edit'), data={**self.initial,
            'description': 'Fictional stale edit after restore', 'edit_token': old_edit['edit_token'],
            'csrf_token': old_edit['csrf_token']})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.row(), restored)
        self.assert_saved(self.action('delete'))
        deleted_again = self.row()
        self.assert_conflict(self.action('restore', controls=old_restore))
        self.assertEqual(self.row(), deleted_again)
        self.assert_saved(self.action('restore'))
        self.assertEqual(self.row()['version'], original['version'] + 4)
        self.assert_safe_audit('employment_history_deleted', 2)
        self.assert_safe_audit('employment_history_restored', 2)

    def test_double_posts_do_not_repeat_changes_or_audits(self):
        for action, audit in (('delete', 'employment_history_deleted'), ('restore', 'employment_history_restored')):
            controls = self.confirmation(action)
            self.assert_saved(self.action(action, controls=controls))
            saved = self.row()
            self.assertEqual(self.action(action, controls=controls).status_code, 404)
            self.assertEqual(self.row(), saved)
            self.assertEqual(len(self.audits(audit)), 1)

    def test_deleted_history_is_not_editable_until_restored(self):
        edit = FormParser(self.client.get(self.path('edit')).get_data(as_text=True)).inputs
        self.assert_saved(self.action('delete'))
        before = self.row()
        self.assertEqual(self.client.get(self.path('edit')).status_code, 404)
        response = self.client.post(self.path('edit'), data={**self.initial,
            'description': 'Fictional edit of removed row', 'csrf_token': edit['csrf_token'], 'edit_token': edit['edit_token']})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.row(), before)
        self.assertEqual(self.audits('employment_history_updated'), [])

    def test_timeline_context_separates_active_and_deleted_entries(self):
        second_id = self.add_history(dict(self.initial, description='Fictional visible active history'))
        self.assert_saved(self.action('delete'))
        contexts = []

        def recorded(sender, template, context, **extra):
            contexts.append(context)

        with template_rendered.connected_to(recorded, self.app):
            response = self.client.get(self.staff_path)
        self.assertEqual(response.status_code, 200)
        context = contexts[-1]
        self.assertEqual({row['id'] for row in context['history']}, {second_id})
        self.assertEqual({row['id'] for row in context['deleted_history']}, {self.history_id})
        self.assertIn('Fictional visible active history', response.get_data(as_text=True))
        self.assertIn('href="' + self.path('restore') + '"', response.get_data(as_text=True))
        self.assert_saved(self.action('restore'))
        contexts.clear()
        with template_rendered.connected_to(recorded, self.app):
            self.client.get(self.staff_path)
        self.assertEqual({row['id'] for row in contexts[-1]['history']}, {self.history_id, second_id})
        self.assertEqual(contexts[-1]['deleted_history'], [])

    def test_delete_audit_database_failure_rolls_back_deletion_and_version(self):
        with self.db() as conn:
            conn.execute("""CREATE TRIGGER fictional_fail_delete_audit BEFORE INSERT ON audit_events
                WHEN NEW.action='employment_history_deleted'
                BEGIN SELECT RAISE(ABORT,'Fictional forced audit failure'); END""")
        before, others = self.row(), self.other_state()
        response = self.action('delete')
        self.assert_conflict(response)
        self.assertNotIn('Fictional forced audit failure', response.get_data(as_text=True))
        self.assertEqual(self.row(), before)
        self.assertEqual(self.other_state(), others)
        self.assertEqual(self.audits('employment_history_deleted'), [])

    def test_restore_audit_database_failure_rolls_back_restoration_and_version(self):
        self.assert_saved(self.action('delete'))
        with self.db() as conn:
            conn.execute("""CREATE TRIGGER fictional_fail_restore_audit BEFORE INSERT ON audit_events
                WHEN NEW.action='employment_history_restored'
                BEGIN SELECT RAISE(ABORT,'Fictional forced audit failure'); END""")
        before, others = self.row(), self.other_state()
        response = self.action('restore')
        self.assert_conflict(response)
        self.assertEqual(self.row(), before)
        self.assertEqual(self.other_state(), others)
        self.assertEqual(self.audits('employment_history_restored'), [])
        self.assert_safe_audit('employment_history_deleted')

    def test_existing_add_edit_flow_versions_only_real_edits_and_no_op_is_unchanged(self):
        original = self.row()
        controls = FormParser(self.client.get(self.path('edit')).get_data(as_text=True)).inputs
        values = dict(self.initial, description='Fictional revised history before deletion')
        response = self.client.post(self.path('edit'), data={**values,
            'csrf_token': controls['csrf_token'], 'edit_token': controls['edit_token']})
        self.assert_saved(response)
        edited = self.row()
        self.assertEqual(edited['version'], original['version'] + 1)
        controls = FormParser(self.client.get(self.path('edit')).get_data(as_text=True)).inputs
        response = self.client.post(self.path('edit'), data={**values,
            'csrf_token': controls['csrf_token'], 'edit_token': controls['edit_token']})
        self.assert_saved(response)
        self.assertEqual(self.row(), edited)
        self.assertEqual(len(self.audits('employment_history_updated')), 1)
        second_id = self.add_history(dict(self.initial, description='Fictional new independent history'))
        self.assertEqual(self.row(second_id)['version'], 1)
        self.assertIsNone(self.row(second_id)['deleted_at'])
        self.assertIsNone(self.row(second_id)['deleted_by'])

    def test_action_token_from_another_admin_session_is_rejected_with_valid_csrf(self):
        controls = self.confirmation('delete')
        second = self.app.test_client()
        self.login(client=second)
        second_controls = self.confirmation('delete', client=second)
        before = self.row()
        response = second.post(self.path('delete'), data={
            'csrf_token': second_controls['csrf_token'], 'action_token': controls['action_token']})
        self.assert_conflict(response)
        self.assertEqual(self.row(), before)

    def test_v3_migration_backs_up_and_preserves_existing_history_creator_and_staff(self):
        source_history = self.row()
        legacy_path = Path(self.temp.name) / 'legacy-history-v3.sqlite3'
        source = sqlite3.connect(self.database)
        destination = sqlite3.connect(legacy_path)
        try:
            source.backup(destination)
            for column in ('deleted_at', 'deleted_by', 'version'):
                destination.execute('ALTER TABLE employment_history DROP COLUMN ' + column)
            destination.execute('PRAGMA user_version=3')
            destination.commit()
        finally:
            destination.close()
            source.close()
        before = {key: value for key, value in source_history.items() if key not in ('deleted_at', 'deleted_by', 'version')}
        with self.db() as conn:
            staff_before = [dict(row) for row in conn.execute('SELECT * FROM staff ORDER BY id')]
        config = dict(TESTING=True, DATABASE=str(legacy_path),
            SECRET_KEY='fictional-v3-history-migration-key', CSRF_ENABLED=True, DEMO=False)
        create_app(config)
        conn = sqlite3.connect(legacy_path)
        conn.row_factory = sqlite3.Row
        try:
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 4)
            migrated = dict(conn.execute('SELECT * FROM employment_history WHERE id=?', (self.history_id,)).fetchone())
            for key, value in before.items():
                self.assertEqual(migrated[key], value, key)
            self.assertIsNone(migrated['deleted_at'])
            self.assertIsNone(migrated['deleted_by'])
            self.assertEqual(migrated['version'], 1)
            self.assertEqual([dict(row) for row in conn.execute('SELECT * FROM staff ORDER BY id')], staff_before)
            deletion_fks = [dict(row) for row in conn.execute('PRAGMA foreign_key_list(employment_history)')
                            if row['from'] == 'deleted_by']
            self.assertEqual(len(deletion_fks), 1)
            self.assertEqual(deletion_fks[0]['table'], 'users')
            self.assertEqual(deletion_fks[0]['to'], 'id')
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
        finally:
            conn.close()
        backups = list((legacy_path.parent / 'backups').glob('*.sqlite3'))
        self.assertTrue(backups)
        for path in backups:
            conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
            conn.row_factory = sqlite3.Row
            try:
                self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 3)
                self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                self.assertEqual(dict(conn.execute('SELECT * FROM employment_history WHERE id=?', (self.history_id,)).fetchone()), before)
            finally:
                conn.close()
        create_app(config)
        self.assertEqual(list((legacy_path.parent / 'backups').glob('*.sqlite3')), backups)
