"""Employment-history editing regressions using disposable fictional records.

Run from staff-system: python -m unittest tests.test_history_edit -v
"""
from html.parser import HTMLParser
import json
from urllib.parse import urlparse
import uuid

from tests.test_system import FormParser, SystemTestCase


class _EditControls(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.buttons = []
        self.selected_values = {}
        self._select = None
        self._link = None
        self._button = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'a':
            self._link = [attrs.get('href', ''), '']
        elif tag == 'button':
            self._button = ''
        elif tag == 'select':
            self._select = attrs.get('name')
        elif tag == 'option' and self._select and 'selected' in attrs:
            self.selected_values[self._select] = attrs.get('value', '')

    def handle_data(self, text):
        if self._link is not None:
            self._link[1] += text
        if self._button is not None:
            self._button += text

    def handle_endtag(self, tag):
        if tag == 'a' and self._link is not None:
            self.links.append((self._link[0], ' '.join(self._link[1].split())))
            self._link = None
        elif tag == 'button' and self._button is not None:
            self.buttons.append(' '.join(self._button.split()))
            self._button = None
        elif tag == 'select':
            self._select = None


class HistoryEditTests(SystemTestCase):
    def setUp(self):
        super().setUp()
        self.staff_path, _ = self.create_staff(job_level='Officer',
            current_address='Fictional existing private profile sentinel',
            doc_code_of_conduct_status='received',
            doc_code_of_conduct_url='https://files.example.test/file/d/fictional-existing-document/view')
        self.staff_uuid = self.staff_path.rsplit('/', 1)[1]
        self.initial = dict(change_type='note', effective_date='2026-11-24',
                            description='Fictional original employment history sentinel')
        self.history_id = self.add_history(self.staff_path, self.initial)
        self.edit_path = self.staff_path + '/history/' + str(self.history_id) + '/edit'

    def add_history(self, staff_path, values):
        response = self.post(staff_path + '/history', values, form_path=staff_path)
        self.assertIn(response.status_code, (302, 303), response.get_data(as_text=True))
        with self.db() as conn:
            row = conn.execute('SELECT id FROM employment_history WHERE staff_id=? ORDER BY id DESC LIMIT 1',
                               (staff_path.rsplit('/', 1)[1],)).fetchone()
        self.assertIsNotNone(row)
        return row['id']

    def history(self, history_id=None):
        with self.db() as conn:
            row = conn.execute('SELECT * FROM employment_history WHERE id=?',
                               (history_id or self.history_id,)).fetchone()
        return dict(row) if row else None

    def profile_state(self):
        with self.db() as conn:
            profile = dict(conn.execute('SELECT * FROM staff WHERE id=?', (self.staff_uuid,)).fetchone())
            details = conn.execute('SELECT * FROM staff_details WHERE staff_id=?', (self.staff_uuid,)).fetchone()
            documents = [dict(row) for row in conn.execute(
                'SELECT * FROM staff_documents WHERE staff_id=? ORDER BY kind', (self.staff_uuid,))]
        return profile, dict(details) if details else None, documents

    def edit_audits(self):
        with self.db() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM audit_events WHERE staff_id=? AND action='employment_history_updated' ORDER BY id",
                (self.staff_uuid,))]

    def edit_controls(self, client=None, path=None):
        client = client or self.client
        response = client.get(path or self.edit_path)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        controls = FormParser(response.get_data(as_text=True)).inputs
        self.assertTrue(controls.get('edit_token'))
        self.assertTrue(controls.get('csrf_token'))
        return controls

    def submit_edit(self, changes=None, *, controls=None, client=None, path=None):
        client = client or self.client
        path = path or self.edit_path
        controls = controls or self.edit_controls(client, path)
        payload = {**self.initial, **(changes or {}),
                   'csrf_token': controls['csrf_token'], 'edit_token': controls['edit_token']}
        return client.post(path, data=payload)

    def test_get_form_has_existing_values_signed_token_save_and_cancel(self):
        response = self.client.get(self.edit_path)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        controls = FormParser(html).inputs
        self.assertTrue(controls.get('edit_token'))
        self.assertEqual(controls.get('effective_date'), self.initial['effective_date'])
        self.assertIn(self.initial['description'], html)
        labels = _EditControls(html)
        self.assertEqual(labels.selected_values.get('change_type'), self.initial['change_type'])
        self.assertIn('Save changes', labels.buttons)
        self.assertTrue(any(text == 'Cancel' and urlparse(href).path == self.staff_path
                            for href, text in labels.links))
        self.assertEqual(self.edit_audits(), [])

    def test_admin_edit_changes_only_history_fields_and_adds_safe_audit(self):
        before = self.history()
        profile = self.profile_state()
        values = dict(change_type='department', effective_date='2026-12-01',
                      description='Fictional corrected history description sentinel')
        response = self.submit_edit(values)
        self.assertIn(response.status_code, (302, 303))
        self.assertEqual(urlparse(response.headers['Location']).path, self.staff_path)
        after = self.history()
        for field, value in values.items():
            self.assertEqual(after[field], value)
        for field in ('id', 'staff_id', 'created_at', 'created_by'):
            self.assertEqual(after[field], before[field], field)
        self.assertEqual(self.profile_state(), profile)
        with self.db() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM employment_history').fetchone()[0], 1)
        audits = self.edit_audits()
        self.assertEqual(len(audits), 1)
        changes = json.loads(audits[0]['changes_json'])
        self.assertEqual(changes['history_id'], self.history_id)
        metadata = json.dumps(changes)
        for field in values:
            self.assertIn(field, metadata)
        self.assertNotIn(values['description'], metadata)
        self.assertNotIn(before['description'], metadata)
        self.assertEqual(audits[0]['actor_id'], before['created_by'])

    def test_hr_may_edit_and_original_creator_timestamp_and_profile_are_preserved(self):
        hr_id = self.create_user('historyhr', 'hr')
        hr = self.app.test_client()
        self.login('historyhr', client=hr)
        with self.db() as conn:
            conn.execute('UPDATE employment_history SET created_at=? WHERE id=?',
                         ('2020-01-02T03:04:05Z', self.history_id))
        before, profile = self.history(), self.profile_state()
        self.assertNotEqual(hr_id, before['created_by'])
        response = self.submit_edit({'description': 'Fictional HR correction sentinel'}, client=hr)
        self.assertIn(response.status_code, (302, 303))
        after = self.history()
        for field in ('id', 'staff_id', 'created_at', 'created_by'):
            self.assertEqual(after[field], before[field], field)
        self.assertEqual(self.edit_audits()[0]['actor_id'], hr_id)
        self.assertEqual(self.profile_state(), profile)

    def test_viewer_cannot_get_or_post_edit_and_does_not_see_history_description(self):
        self.create_user('historyviewer', 'viewer')
        viewer = self.app.test_client()
        self.login('historyviewer', client=viewer)
        before, profile = self.history(), self.profile_state()
        token = self.csrf('/staff', client=viewer)
        self.assertEqual(viewer.get(self.edit_path).status_code, 403)
        response = viewer.post(self.edit_path, data={**self.initial, 'csrf_token': token, 'edit_token': 'invalid'})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(self.initial['description'], viewer.get(self.staff_path).get_data(as_text=True))
        self.assertEqual(self.history(), before)
        self.assertEqual(self.profile_state(), profile)
        self.assertEqual(self.edit_audits(), [])

    def test_missing_or_invalid_csrf_blocks_otherwise_valid_edit(self):
        controls = self.edit_controls()
        before = self.history()
        for token in (None, 'invalid-csrf-token'):
            with self.subTest(csrf_present=token is not None):
                data = {**self.initial, 'description': 'Fictional forbidden CSRF edit',
                        'edit_token': controls['edit_token']}
                if token is not None:
                    data['csrf_token'] = token
                self.assertIn(self.client.post(self.edit_path, data=data).status_code, (400, 403))
        self.assertEqual(self.history(), before)
        self.assertEqual(self.edit_audits(), [])

    def test_missing_or_tampered_edit_token_is_a_conflict(self):
        controls = self.edit_controls()
        token = controls['edit_token']
        tampered = ('A' if token[0] != 'A' else 'B') + token[1:]
        before = self.history()
        for edit_token in (None, tampered):
            with self.subTest(token_present=edit_token is not None):
                data = {**self.initial, 'description': 'Fictional forbidden token edit',
                        'csrf_token': controls['csrf_token']}
                if edit_token is not None:
                    data['edit_token'] = edit_token
                self.assertEqual(self.client.post(self.edit_path, data=data).status_code, 409)
        self.assertEqual(self.history(), before)
        self.assertEqual(self.edit_audits(), [])

    def test_concurrent_stale_form_cannot_overwrite_a_saved_correction(self):
        second = self.app.test_client()
        self.login(client=second)
        first_controls = self.edit_controls()
        stale_controls = self.edit_controls(second)
        profile = self.profile_state()
        response = self.submit_edit({'description': 'Fictional first saved correction'}, controls=first_controls)
        self.assertIn(response.status_code, (302, 303))
        saved = self.history()
        response = self.submit_edit({'description': 'Fictional stale overwrite attempt'},
                                    controls=stale_controls, client=second)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.history(), saved)
        self.assertEqual(len(self.edit_audits()), 1)
        self.assertEqual(self.profile_state(), profile)

    def test_edit_token_from_one_entry_cannot_authorize_another(self):
        second_id = self.add_history(self.staff_path, dict(self.initial, description='Fictional second entry'))
        second_path = self.staff_path + '/history/' + str(second_id) + '/edit'
        before = self.history(second_id)
        response = self.submit_edit({'description': 'Fictional cross-entry attempt'},
                                    controls=self.edit_controls(), path=second_path)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.history(second_id), before)
        self.assertEqual(self.edit_audits(), [])

    def test_concurrent_change_type_or_date_also_invalidates_a_previously_open_form(self):
        for field, value in (('change_type', 'status'), ('effective_date', '2026-12-03')):
            with self.subTest(field=field):
                controls = self.edit_controls()
                with self.db() as conn:
                    conn.execute('UPDATE employment_history SET ' + field + '=? WHERE id=?',
                                 (value, self.history_id))
                concurrent = self.history()
                response = self.submit_edit({'description': 'Fictional stale history attempt'}, controls=controls)
                self.assertEqual(response.status_code, 409)
                self.assertEqual(self.history(), concurrent)
        self.assertEqual(self.edit_audits(), [])

    def test_missing_staff_missing_entry_and_wrong_staff_pair_are_404(self):
        other_staff, _ = self.create_staff()
        paths = (self.staff_path + '/history/999999/edit',
                 '/staff/' + str(uuid.uuid4()) + '/history/' + str(self.history_id) + '/edit',
                 '/staff/not-a-staff-uuid/history/' + str(self.history_id) + '/edit',
                 other_staff + '/history/' + str(self.history_id) + '/edit')
        controls = self.edit_controls()
        before = self.history()
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
                self.assertEqual(self.submit_edit(controls=controls, path=path).status_code, 404)
        self.assertEqual(self.history(), before)
        self.assertEqual(self.edit_audits(), [])

    def test_invalid_type_date_blank_or_overlong_description_never_changes_history(self):
        controls = self.edit_controls()
        before, profile = self.history(), self.profile_state()
        cases = ({'change_type': 'assignment'}, {'change_type': ''},
                 {'effective_date': '2026-02-30'}, {'effective_date': '01/12/2026'},
                 {'effective_date': ''}, {'description': '   '}, {'description': 'X' * 2001})
        for changes in cases:
            with self.subTest(field=next(iter(changes))):
                response = self.submit_edit(changes, controls=controls)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.history(), before)
                self.assertEqual(self.profile_state(), profile)
        self.assertEqual(self.edit_audits(), [])

    def test_two_thousand_character_description_is_accepted(self):
        description = 'D' * 2000
        response = self.submit_edit({'description': description})
        self.assertIn(response.status_code, (302, 303))
        self.assertEqual(self.history()['description'], description)
        self.assertEqual(len(self.edit_audits()), 1)
        self.assertNotIn(description, self.edit_audits()[0]['changes_json'])

    def test_no_op_save_redirects_without_new_audit_or_profile_change(self):
        before, profile = self.history(), self.profile_state()
        response = self.submit_edit()
        self.assertIn(response.status_code, (302, 303))
        self.assertEqual(urlparse(response.headers['Location']).path, self.staff_path)
        self.assertEqual(self.history(), before)
        self.assertEqual(self.profile_state(), profile)
        self.assertEqual(self.edit_audits(), [])

    def test_description_is_escaped_in_profile_and_edit_form_and_not_in_audit_values(self):
        description = '<script>alert("Fictional history sentinel")</script><b>Private & fictional</b>'
        response = self.submit_edit({'description': description})
        self.assertIn(response.status_code, (302, 303))
        self.assertEqual(self.history()['description'], description)
        for path in (self.staff_path, self.edit_path):
            html = self.client.get(path).get_data(as_text=True)
            self.assertNotIn(description, html)
            self.assertNotIn('<script>alert(', html)
            self.assertIn('&lt;script&gt;', html)
            self.assertIn('Private &amp; fictional', html)
        audit = json.loads(self.edit_audits()[0]['changes_json'])
        self.assertNotIn(description, json.dumps(audit))
        self.assertNotIn('Fictional history sentinel', json.dumps(audit))

    def test_original_add_history_flow_still_creates_independent_entries(self):
        second = dict(change_type='position', effective_date='2026-12-01',
                      description='Fictional additional position history')
        profile = self.profile_state()
        second_id = self.add_history(self.staff_path, second)
        self.assertNotEqual(second_id, self.history_id)
        self.assertEqual(self.history()['description'], self.initial['description'])
        self.assertEqual(self.history(second_id)['description'], second['description'])
        self.assertEqual(self.profile_state(), profile)
        with self.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM audit_events WHERE action='employment_history_added'").fetchone()[0], 2)
        self.assertEqual(self.edit_audits(), [])
