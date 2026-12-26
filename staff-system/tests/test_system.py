"""Independent HTTP integration tests with disposable SQLite databases.

Run from staff-system: python -m unittest discover -s tests -v
All people, contact details and identifiers used here are fictional.
"""

from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path
import re
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import create_app
from db import init_db


class FormParser(HTMLParser):
    """Read public form controls without relying on CSS or template layout."""

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.inputs = {}
        self.selects = {}
        self.actions = []
        self._select = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name"):
            self.inputs[attrs["name"]] = attrs.get("value", "")
        elif tag == "select":
            self._select = attrs.get("name")
            self.selects.setdefault(self._select, [])
        elif tag == "option" and self._select:
            self.selects[self._select].append(attrs.get("value", ""))
        elif tag == "form":
            self.actions.append(attrs.get("action", ""))

    def handle_endtag(self, tag):
        if tag == "select":
            self._select = None


class SystemTestCase(unittest.TestCase):
    PROVISION = True
    PASSWORD = "Fictional-test-password-426!"

    def setUp(self):
        # A test-local directory also works when Windows redirects system TEMP
        # into an application-container path that SQLite cannot open.
        self.temp = tempfile.TemporaryDirectory(prefix=".tmp-", dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        self.database = str(Path(self.temp.name) / "staff.sqlite3")
        self.app = create_app({
            "TESTING": True,
            "DOCUMENT_HOSTS": ("files.example.test",),
            "DATABASE": self.database,
            "SECRET_KEY": "test-only-disposable-key-not-for-deployment",
            "DEMO": False,
            "CSRF_ENABLED": True,
        })
        with self.app.app_context():
            init_db()
        self.client = self.app.test_client()
        self.counter = 0
        if self.PROVISION:
            response = self.post("/setup", {
                "username": "testadmin",
                "display_name": "Fictional Administrator",
                "password": self.PASSWORD,
                "password_confirm": self.PASSWORD,
            })
            self.assertIn(response.status_code, (200, 302, 303), response.get_data(as_text=True))
            self.login()

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.database)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def csrf(self, path, client=None):
        client = client or self.client
        response = client.get(path)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        token = FormParser(response.get_data(as_text=True)).inputs.get("csrf_token")
        self.assertTrue(token, f"Missing CSRF hidden field on {path}")
        return token

    def post(self, path, data=None, *, form_path=None, client=None, **kwargs):
        client = client or self.client
        payload = dict(data or {})
        payload.setdefault("csrf_token", self.csrf(form_path or path, client))
        response = client.post(path, data=payload, **kwargs)
        if kwargs.get("content_type") == "multipart/form-data":
            # The test client spools large synthetic requests independently of Flask.
            response.request.environ["wsgi.input"].close()
        return response

    def login(self, username="testadmin", password=None, *, client=None):
        client = client or self.client
        with client.session_transaction() as session:
            session.clear()
        response = self.post("/login", {
            "username": username, "password": password or self.PASSWORD,
        }, client=client)
        self.assertIn(response.status_code, (302, 303), response.get_data(as_text=True))
        if urlparse(response.headers["Location"]).path == "/account/password":
            initial = password or self.PASSWORD
            response = self.post("/account/password", {
                "old_password": initial,
                "password": initial + "-selfchanged",
                "password_confirm": initial + "-selfchanged",
            }, client=client)
            self.assertIn(response.status_code, (302, 303), response.get_data(as_text=True))
        self.assertEqual(client.get("/staff").status_code, 200)
        return client

    def staff_data(self, **overrides):
        self.counter += 1
        response = self.client.get("/staff/new")
        self.assertEqual(response.status_code, 200)
        controls = FormParser(response.get_data(as_text=True))
        data = {
            "staff_id": f"TEST-{self.counter:04}",
            "full_name": f"Fictional Staff {self.counter}",
            "email": f"fictional{self.counter}@example.test",
            "phone": "+00 000 000 000",
            "start_date": "2026-11-23",
            "supervisor_id": "",
        }
        for field in ("department_id", "position_id", "location_id", "employment_type_id", "status_id"):
            options = [v for v in controls.selects.get(field, []) if v]
            self.assertTrue(options, f"Missing configured choices for {field}")
            data[field] = options[0]
        data.update(overrides)
        return data

    def create_staff(self, **overrides):
        data = self.staff_data(**overrides)
        response = self.post("/staff/new", data)
        self.assertIn(response.status_code, (302, 303), response.get_data(as_text=True))
        path = urlparse(response.headers["Location"]).path
        self.assertRegex(path, r"^/staff/[0-9a-fA-F-]{36}$")
        self.assertEqual(self.client.get(path).status_code, 200)
        return path, data

    def create_user(self, username, role):
        response = self.post("/admin/users", {
            "username": username, "display_name": f"Fictional {role}",
            "password": self.PASSWORD, "role": role,
        })
        self.assertIn(response.status_code, (200, 302, 303), response.get_data(as_text=True))
        with self.db() as connection:
            row = connection.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        self.assertIsNotNone(row)
        return row["id"]

    def assert_rejected(self, response):
        self.assertIn(response.status_code, (200, 400, 409, 422), response.get_data(as_text=True))
        self.assertNotIn(response.status_code, (302, 303))


class SetupTests(SystemTestCase):
    PROVISION = False

    def test_setup_requires_csrf(self):
        response = self.client.post("/setup", data={
            "username": "testadmin", "display_name": "Fictional Admin",
            "password": self.PASSWORD, "password_confirm": self.PASSWORD,
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get("/setup").status_code, 200)

    def test_setup_is_restricted_to_loopback(self):
        response = self.client.get("/setup", environ_overrides={"REMOTE_ADDR": "203.0.113.45"})
        self.assertIn(response.status_code, (403, 404))
        token = self.csrf("/setup")
        response = self.client.post("/setup", data={
            "csrf_token": token, "username": "remote-admin", "display_name": "Fictional Remote",
            "password": self.PASSWORD, "password_confirm": self.PASSWORD,
        }, environ_overrides={"REMOTE_ADDR": "203.0.113.45"})
        self.assertIn(response.status_code, (403, 404))

    def test_setup_rejects_password_mismatch(self):
        response = self.post("/setup", {
            "username": "testadmin", "display_name": "Fictional Admin",
            "password": self.PASSWORD, "password_confirm": "different-password",
        })
        self.assert_rejected(response)
        with self.db() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0], 0)

    def test_setup_rejects_untrusted_host_on_loopback(self):
        response = self.client.get("/setup", headers={"Host": "attacker.example.test"})
        self.assertIn(response.status_code, (400, 403, 404))


class AuthenticationTests(SystemTestCase):
    def test_setup_cannot_create_a_second_administrator(self):
        response = self.client.get("/setup")
        self.assertIn(response.status_code, (302, 303, 403, 404))
        with self.db() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)

    def test_private_pages_require_login(self):
        anonymous = self.app.test_client()
        for path in ("/staff", "/reports", "/staff/export.csv", "/admin/users", "/admin/settings", "/admin/integrations"):
            with self.subTest(path=path):
                response = anonymous.get(path)
                self.assertIn(response.status_code, (302, 303, 401))
        self.assertEqual(anonymous.get("/api/v1/staff").status_code, 401)

    def test_login_and_logout_require_csrf(self):
        anonymous = self.app.test_client()
        response = anonymous.post("/login", data={"username": "testadmin", "password": self.PASSWORD})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.post("/logout").status_code, 400)
        self.assertEqual(self.client.get("/staff").status_code, 200)

    def test_login_attempts_are_rate_limited(self):
        anonymous = self.app.test_client()
        statuses = []
        for _ in range(6):
            token = self.csrf("/login", anonymous)
            response = anonymous.post("/login", data={
                "username": "nonexistent-test-user", "password": "incorrect",
                "csrf_token": token,
            })
            statuses.append(response.status_code)
        self.assertEqual(statuses[-1], 429, statuses)

    def test_missing_or_wrong_csrf_blocks_write(self):
        data = self.staff_data()
        self.assertEqual(self.client.post("/staff/new", data=data).status_code, 400)
        self.assertEqual(self.client.post("/staff/new", data={**data, "csrf_token": "forged"}).status_code, 400)
        self.assertNotIn(data["full_name"], self.client.get("/staff").get_data(as_text=True))

    def test_csrf_token_is_bound_to_its_browser_session(self):
        other = self.login(client=self.app.test_client())
        token = self.csrf("/staff/new", self.client)
        response = other.post("/staff/new", data={**self.staff_data(), "csrf_token": token})
        self.assertEqual(response.status_code, 400)

    def test_security_headers_and_session_cookie_protect_private_pages(self):
        response = self.client.get("/staff")
        self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(response.headers.get("X-Frame-Options"), "DENY")
        self.assertIn("no-store", response.headers.get("Cache-Control", ""))
        self.assertIn("frame-ancestors 'none'", response.headers.get("Content-Security-Policy", ""))
        with self.client.session_transaction() as session:
            session.clear()
        response = self.post("/login", {"username": "testadmin", "password": self.PASSWORD})
        cookie = response.headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)

    def test_passwords_are_stored_as_hashes(self):
        with self.db() as connection:
            stored = connection.execute("SELECT password_hash FROM users WHERE username='testadmin'").fetchone()[0]
        self.assertNotEqual(stored, self.PASSWORD)
        self.assertNotIn(self.PASSWORD, stored)
        from werkzeug.security import check_password_hash
        self.assertTrue(check_password_hash(stored, self.PASSWORD))


class StaffTests(SystemTestCase):
    def test_create_search_detail_edit_and_stable_uuid(self):
        path, data = self.create_staff(full_name="Fictional Cypress Test")
        self.assertIn("Fictional Cypress Test", self.client.get("/staff?q=Cypress").get_data(as_text=True))
        self.assertNotIn("Fictional Cypress Test", self.client.get("/staff?q=nonmatching-value").get_data(as_text=True))
        page = self.client.get(path + "/edit")
        version = FormParser(page.get_data(as_text=True)).inputs.get("version")
        self.assertIsNotNone(version)
        response = self.post(path + "/edit", {**data, "full_name": "Fictional Revised Test", "version": version})
        self.assertIn(response.status_code, (302, 303), response.get_data(as_text=True))
        self.assertEqual(urlparse(response.headers["Location"]).path, path)
        self.assertIn("Fictional Revised Test", self.client.get(path).get_data(as_text=True))
        with self.db() as connection:
            actions = [row[0] for row in connection.execute("SELECT action FROM audit_events WHERE staff_id = ? ORDER BY id", (path.rsplit("/", 1)[1],))]
        self.assertIn("staff_created", actions)
        self.assertIn("staff_updated", actions)

    def test_required_fields_are_validated(self):
        for field in ("staff_id", "full_name", "department_id", "position_id", "status_id", "start_date"):
            with self.subTest(field=field):
                data = self.staff_data(**{field: ""})
                response = self.post("/staff/new", data)
                self.assert_rejected(response)
                if field != "full_name":
                    self.assertNotIn(data["full_name"], self.client.get("/staff").get_data(as_text=True))

    def test_optional_fields_may_be_empty(self):
        path, _ = self.create_staff(email="", phone="", location_id="", employment_type_id="", supervisor_id="")
        self.assertEqual(self.client.get(path).status_code, 200)

    def test_directory_filters_and_filtered_export_reconcile(self):
        controls = FormParser(self.client.get("/staff/new").get_data(as_text=True))
        alternative = {}
        for field in ("department_id", "position_id", "status_id", "location_id"):
            options = [v for v in controls.selects[field] if v]
            self.assertGreaterEqual(len(options), 2)
            alternative[field] = options[1]
        _, first = self.create_staff(full_name="Fictional Filter First")
        self.create_staff(full_name="Fictional Filter Second", **alternative)
        for query, field in (("department", "department_id"), ("position", "position_id"), ("status", "status_id"), ("location", "location_id")):
            with self.subTest(query=query):
                response = self.client.get("/staff", query_string={query: first[field]})
                self.assertEqual(response.status_code, 200)
                self.assertIn("Fictional Filter First", response.get_data(as_text=True))
                self.assertNotIn("Fictional Filter Second", response.get_data(as_text=True))
        none = self.client.get("/staff", query_string={"department": first["department_id"], "status": alternative["status_id"]})
        self.assertNotIn("Fictional Filter First", none.get_data(as_text=True))
        self.assertNotIn("Fictional Filter Second", none.get_data(as_text=True))
        export = self.client.get("/staff/export.csv", query_string={"department": first["department_id"]}).get_data(as_text=True)
        self.assertIn("Fictional Filter First", export)
        self.assertNotIn("Fictional Filter Second", export)

    def test_invalid_email_dates_and_reference_values_are_rejected(self):
        invalid = [
            {"email": "not-an-email"}, {"start_date": "2026-02-30"},
            {"start_date": "23/11/2026"}, {"department_id": "999999999"},
            {"position_id": "999999999"}, {"status_id": "999999999"},
            {"location_id": "999999999"}, {"employment_type_id": "999999999"},
            {"supervisor_id": "00000000-0000-0000-0000-000000000000"},
        ]
        for overrides in invalid:
            with self.subTest(overrides=overrides):
                response = self.post("/staff/new", self.staff_data(**overrides))
                self.assert_rejected(response)

    def test_reference_values_cannot_be_used_in_the_wrong_group(self):
        data = self.staff_data()
        self.assert_rejected(self.post("/staff/new", {**data, "department_id": data["position_id"]}))

    def test_staff_id_is_nfkc_casefold_unique(self):
        self.create_staff(staff_id="Tést-AbC")
        for duplicate in ("tést-abc", "Ｔést-ＡbＣ", "Te\u0301st-AbC"):
            with self.subTest(duplicate=duplicate):
                self.assert_rejected(self.post("/staff/new", self.staff_data(staff_id=duplicate)))

    def test_duplicate_staff_id_is_rejected_on_edit(self):
        self.create_staff(staff_id="UNIQUE-A")
        path, data = self.create_staff(staff_id="UNIQUE-B")
        version = FormParser(self.client.get(path + "/edit").get_data(as_text=True)).inputs["version"]
        self.assert_rejected(self.post(path + "/edit", {**data, "staff_id": "unique-a", "version": version}))
        self.assertIn("UNIQUE-B", self.client.get(path).get_data(as_text=True))

    def test_staff_cannot_supervise_themselves(self):
        path, data = self.create_staff()
        version = FormParser(self.client.get(path + "/edit").get_data(as_text=True)).inputs["version"]
        response = self.post(path + "/edit", {**data, "supervisor_id": path.rsplit("/", 1)[1], "version": version})
        self.assert_rejected(response)

    def test_stale_edit_returns_conflict_and_preserves_first_save(self):
        path, data = self.create_staff()
        version = FormParser(self.client.get(path + "/edit").get_data(as_text=True)).inputs["version"]
        first = self.post(path + "/edit", {**data, "full_name": "First Saved Name", "version": version})
        self.assertIn(first.status_code, (302, 303))
        stale = self.post(path + "/edit", {**data, "full_name": "Stale Overwrite Name", "version": version})
        self.assertEqual(stale.status_code, 409)
        detail = self.client.get(path).get_data(as_text=True)
        self.assertIn("First Saved Name", detail)
        self.assertNotIn("Stale Overwrite Name", detail)

    def test_search_treats_sql_wildcards_literally_and_handles_quotes(self):
        self.create_staff(full_name="Fictional Ordinary Person")
        self.create_staff(full_name="Fictional Percent%Person")
        self.create_staff(full_name="Fictional Under_score Person")
        percent = self.client.get("/staff", query_string={"q": "%"}).get_data(as_text=True)
        self.assertIn("Percent%Person", percent)
        self.assertNotIn("Ordinary Person", percent)
        underscore = self.client.get("/staff", query_string={"q": "_"}).get_data(as_text=True)
        self.assertIn("Under_score Person", underscore)
        self.assertNotIn("Ordinary Person", underscore)
        injection = self.client.get("/staff", query_string={"q": "' OR 1=1 --"})
        self.assertEqual(injection.status_code, 200)
        self.assertNotIn("Ordinary Person", injection.get_data(as_text=True))

    def test_staff_content_is_html_escaped(self):
        payload = '<script>alert("fictional-test")</script>'
        path, _ = self.create_staff(full_name=payload)
        for response in (self.client.get("/staff"), self.client.get(path), self.client.get(path + "/edit")):
            with self.subTest(path=response.request.path):
                html = response.get_data(as_text=True)
                self.assertNotIn(payload, html)
                self.assertIn("&lt;script&gt;", html)

    def test_history_is_recorded_and_displayed(self):
        path, _ = self.create_staff()
        response = self.post(path + "/history", {
            "effective_date": "2026-11-24", "change_type": "department",
            "description": "Fictional reassignment for integration test",
        }, form_path=path)
        self.assertIn(response.status_code, (302, 303), response.get_data(as_text=True))
        self.assertIn("Fictional reassignment for integration test", self.client.get(path).get_data(as_text=True))

    def test_history_rejects_invalid_date(self):
        path, _ = self.create_staff()
        response = self.post(path + "/history", {
            "effective_date": "2026-02-31", "change_type": "department",
            "description": "Invalid fictional event",
        }, form_path=path)
        self.assert_rejected(response)
        self.assertNotIn("Invalid fictional event", self.client.get(path).get_data(as_text=True))

    def test_reports_and_csv_contain_created_staff(self):
        self.create_staff(full_name="Fictional Report Person")
        self.assertEqual(self.client.get("/reports").status_code, 200)
        response = self.client.get("/staff/export.csv")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response.content_type)
        self.assertIn("Fictional Report Person", response.get_data(as_text=True))
        self.assertIn("attachment", response.headers.get("Content-Disposition", ""))

    def test_csv_prevents_spreadsheet_formula_injection(self):
        for index, prefix in enumerate(("=", "+", "-", "@")):
            self.create_staff(staff_id=f"CSV-{index}", full_name=prefix + "Fictional formula payload")
        import csv
        import io
        rows = list(csv.reader(io.StringIO(self.client.get("/staff/export.csv").get_data(as_text=True).lstrip("\ufeff"))))
        for row in rows[1:]:
            for cell in row:
                if "Fictional formula payload" in cell:
                    self.assertTrue(cell.startswith(("'", "\t")), cell)

    def test_missing_staff_returns_not_found(self):
        self.assertEqual(self.client.get("/staff/00000000-0000-0000-0000-000000000000").status_code, 404)
        self.assertEqual(self.client.get("/staff/not-a-real-id").status_code, 404)


class PermissionTests(SystemTestCase):
    def test_reference_administration_adds_a_usable_option(self):
        label = "Fictional Custom Department"
        response = self.post("/admin/settings", {"group": "departments", "label": label})
        self.assertIn(response.status_code, (302, 303))
        self.assertIn(label, self.client.get("/staff/new").get_data(as_text=True))
        with self.db() as connection:
            reference_id = connection.execute("SELECT id FROM reference_values WHERE group_name='departments' AND label = ?", (label,)).fetchone()[0]
        path, _ = self.create_staff(department_id=str(reference_id))
        self.assertIn(label, self.client.get(path).get_data(as_text=True))
        self.assert_rejected(self.post("/admin/settings", {"group": "departments", "label": label.lower()}))

    def test_reference_administration_rejects_unknown_groups(self):
        self.assert_rejected(self.post("/admin/settings", {"group": "unauthorized-group", "label": "Fictional option"}))

    def test_new_account_must_change_initial_password(self):
        self.create_user("initial-test", "hr")
        user = self.app.test_client()
        response = self.post("/login", {"username": "initial-test", "password": self.PASSWORD}, client=user)
        self.assertEqual(urlparse(response.headers["Location"]).path, "/account/password")
        blocked = user.get("/staff")
        self.assertIn(blocked.status_code, (302, 303))
        self.assertEqual(urlparse(blocked.headers["Location"]).path, "/account/password")
        denied_change = self.post("/account/password", {
            "old_password": "incorrect", "password": "Fictional-confirmed-password-9!",
            "password_confirm": "Fictional-confirmed-password-9!",
        }, client=user)
        self.assert_rejected(denied_change)

    def test_viewer_can_read_directory_and_profile_without_contacts(self):
        path, _ = self.create_staff(full_name="Fictional Viewer Visible", email="secret-contact@example.test", phone="999-123-SECRET")
        self.create_user("viewer-test", "viewer")
        viewer = self.login("viewer-test", client=self.app.test_client())
        for endpoint in ("/staff", path):
            response = viewer.get(endpoint)
            self.assertEqual(response.status_code, 200)
            html = response.get_data(as_text=True)
            self.assertIn("Fictional Viewer Visible", html)
            self.assertNotIn("secret-contact@example.test", html)
            self.assertNotIn("999-123-SECRET", html)
        for endpoint in ("/staff/new", path + "/edit", "/staff/export.csv", "/admin/users", "/admin/settings", "/admin/integrations"):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(viewer.get(endpoint).status_code, 403)
        token = self.csrf("/staff", viewer)
        self.assertEqual(viewer.post(path + "/history", data={"csrf_token": token, "effective_date": "2026-11-24", "change_type": "Assignment", "description": "Forbidden"}).status_code, 403)
        self.assertEqual(viewer.post("/staff/new", data={"csrf_token": token}).status_code, 403)
        self.assertEqual(viewer.post(path + "/edit", data={"csrf_token": token}).status_code, 403)
        self.assertEqual(viewer.post("/admin/integrations", data={"csrf_token": token, "name": "forbidden-token", "expires_in_days": "30"}).status_code, 403)

    def test_hr_can_manage_staff_but_cannot_administer_users_or_tokens(self):
        self.create_user("hr-test", "hr")
        hr = self.login("hr-test", client=self.app.test_client())
        self.assertEqual(hr.get("/staff/new").status_code, 200)
        self.assertEqual(hr.get("/reports").status_code, 200)
        self.assertEqual(hr.get("/staff/export.csv").status_code, 200)
        for endpoint in ("/admin/users", "/admin/settings", "/admin/integrations"):
            self.assertEqual(hr.get(endpoint).status_code, 403)
            self.assertEqual(hr.post(endpoint, data={"csrf_token": self.csrf("/staff", hr)}).status_code, 403)

    def test_user_cannot_assign_an_unknown_role(self):
        response = self.post("/admin/users", {
            "username": "invalidrole", "display_name": "Fictional Invalid Role",
            "password": self.PASSWORD, "role": "superuser",
        })
        self.assert_rejected(response)
        with self.db() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM users WHERE username='invalidrole'").fetchone()[0], 0)

    def test_deactivation_invalidates_existing_session(self):
        user_id = self.create_user("disable-test", "hr")
        user = self.login("disable-test", client=self.app.test_client())
        self.assertEqual(user.get("/staff").status_code, 200)
        response = self.post(f"/admin/users/{user_id}/status", {"active": "0"}, form_path="/admin/users")
        self.assertIn(response.status_code, (302, 303))
        self.assertIn(user.get("/staff").status_code, (302, 303, 401))

    def test_password_reset_invalidates_existing_session(self):
        user_id = self.create_user("reset-test", "hr")
        user = self.login("reset-test", client=self.app.test_client())
        response = self.post(f"/admin/users/{user_id}/password", {"password": "Replacement-test-password-927!"}, form_path="/admin/users")
        self.assertIn(response.status_code, (302, 303))
        self.assertIn(user.get("/staff").status_code, (302, 303, 401))
        self.login("reset-test", "Replacement-test-password-927!", client=user)

    def test_last_active_administrator_cannot_be_disabled(self):
        with self.db() as connection:
            admin_id = connection.execute("SELECT id FROM users WHERE username='testadmin'").fetchone()[0]
        response = self.post(f"/admin/users/{admin_id}/status", {"active": "0"}, form_path="/admin/users")
        self.assert_rejected(response)
        self.assertEqual(self.client.get("/admin/users").status_code, 200)


class IntegrationTests(SystemTestCase):
    def issue_token(self):
        response = self.post("/admin/integrations", {
            "name": "Fictional integration test", "expires_in_days": "30",
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        html = response.get_data(as_text=True)
        matches = re.findall(r"staff_[A-Za-z0-9_-]{40,}", html)
        self.assertTrue(matches, "New token must be disclosed on its creation response")
        token = matches[0]
        actions = FormParser(html).actions
        token_ids = [re.search(r"/admin/integrations/(\d+)/revoke$", action) for action in actions]
        token_ids = [int(match.group(1)) for match in token_ids if match]
        self.assertTrue(token_ids, "Issued tokens must have a revoke control")
        return token, token_ids[-1]

    def test_api_requires_a_valid_bearer_token(self):
        for headers in ({}, {"Authorization": "Bearer invalid"}, {"Authorization": "Basic invalid"}):
            with self.subTest(headers=headers):
                response = self.client.get("/api/v1/staff", headers=headers)
                self.assertEqual(response.status_code, 401)
                self.assertIsInstance(response.get_json(), dict)

    def test_token_is_shown_once_and_never_saved_in_plaintext(self):
        token, _ = self.issue_token()
        self.assertNotIn(token, self.client.get("/admin/integrations").get_data(as_text=True))
        self.assertNotIn(token.encode(), Path(self.database).read_bytes())

    def test_api_exposes_only_business_fields_and_stable_identity(self):
        path, data = self.create_staff(full_name="Fictional Integration Person", email="private-api-test@example.test", phone="000-PRIVATE-API")
        token, _ = self.issue_token()
        headers = {"Authorization": "Bearer " + token}
        response = self.client.get("/api/v1/staff", headers=headers)
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["pagination"]["total"], 1)
        self.assertEqual(len(payload["data"]), 1)
        record = payload["data"][0]
        self.assertEqual(record["id"], path.rsplit("/", 1)[1])
        self.assertEqual(record["staff_id"], data["staff_id"])
        self.assertEqual(record["full_name"], "Fictional Integration Person")
        for field in ("email", "phone", "password_hash", "notes"):
            self.assertNotIn(field, record)
        detail = self.client.get("/api/v1" + path, headers=headers)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.get_json()["data"]["id"], record["id"])
        self.assertNotIn("private-api-test@example.test", detail.get_data(as_text=True))
        self.assertNotIn("000-PRIVATE-API", detail.get_data(as_text=True))

    def test_api_supports_search_filters_and_pagination(self):
        _, first = self.create_staff(full_name="Fictional Cedar Alpha")
        self.create_staff(full_name="Fictional Birch Beta")
        token, _ = self.issue_token()
        headers = {"Authorization": "Bearer " + token}
        response = self.client.get("/api/v1/staff", headers=headers, query_string={"q": "Cedar", "department": first["department_id"], "position": first["position_id"], "status": first["status_id"], "location": first["location_id"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["pagination"]["total"], 1)
        page = self.client.get("/api/v1/staff", headers=headers, query_string={"page": "2", "per_page": "1"})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.get_json()["pagination"]["page"], 2)
        self.assertEqual(page.get_json()["pagination"]["total"], 2)
        self.assertEqual(len(page.get_json()["data"]), 1)
        self.assertEqual(self.client.post("/api/v1/staff", headers={**headers, "X-CSRF-Token": self.csrf("/staff")}).status_code, 405)

    def test_revoked_token_is_rejected_immediately(self):
        token, token_id = self.issue_token()
        headers = {"Authorization": "Bearer " + token}
        self.assertEqual(self.client.get("/api/v1/staff", headers=headers).status_code, 200)
        response = self.post(f"/admin/integrations/{token_id}/revoke", form_path="/admin/integrations")
        self.assertIn(response.status_code, (302, 303))
        self.assertEqual(self.client.get("/api/v1/staff", headers=headers).status_code, 401)

    def test_expired_token_is_rejected_immediately(self):
        token, token_id = self.issue_token()
        headers = {"Authorization": "Bearer " + token}
        self.assertEqual(self.client.get("/api/v1/staff", headers=headers).status_code, 200)
        with self.db() as connection:
            connection.execute("UPDATE api_tokens SET expires_at = '2000-01-01T00:00:00Z' WHERE id = ?", (token_id,))
        self.assertEqual(self.client.get("/api/v1/staff", headers=headers).status_code, 401)

    def test_token_expiry_must_be_between_one_and_365_days(self):
        for days in ("0", "-1", "366", "invalid"):
            with self.subTest(days=days):
                response = self.post("/admin/integrations", {"name": "Fictional invalid expiry", "expires_in_days": days})
                self.assert_rejected(response)
        with self.db() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM api_tokens").fetchone()[0], 0)


class RecoveryTests(SystemTestCase):
    """Exercise the documented operator commands against test-only databases."""

    def cli(self, *args):
        env = os.environ.copy()
        env.update({"STAFF_DATABASE": self.database,
                    "STAFF_SECRET_KEY": self.app.config["SECRET_KEY"], "STAFF_DEMO": "0"})
        return subprocess.run([sys.executable, "manage.py", *map(str, args)],
                              cwd=Path(__file__).resolve().parents[1], env=env,
                              capture_output=True, text=True, timeout=40)

    def backup(self):
        output = Path(self.temp.name) / "snapshot.sqlite3"
        result = self.cli("backup", "--output", output)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(output.is_file())
        return output

    def test_backup_restore_preserves_identity_and_reconciles_records(self):
        first_path, _ = self.create_staff(full_name="Fictional Snapshot Person")
        snapshot = self.backup()
        second_path, _ = self.create_staff(full_name="Fictional After Snapshot")
        result = self.cli("restore", "--source", snapshot, "--confirm")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.cli("check").returncode, 0)
        self.login()
        self.assertEqual(self.client.get(first_path).status_code, 200)
        self.assertEqual(self.client.get(second_path).status_code, 404)
        with self.db() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM staff").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(len(list(Path(self.temp.name).glob("before-restore-*.sqlite3"))), 1)

    def test_backup_refuses_to_overwrite_an_existing_snapshot(self):
        self.create_staff()
        snapshot = self.backup()
        original = snapshot.read_bytes()
        result = self.cli("backup", "--output", snapshot)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(snapshot.read_bytes(), original)

    def test_restore_requires_confirmation_and_rejects_corrupt_source(self):
        self.create_staff()
        snapshot = self.backup()
        baseline = Path(self.database).read_bytes()
        self.assertNotEqual(self.cli("restore", "--source", snapshot).returncode, 0)
        self.assertEqual(Path(self.database).read_bytes(), baseline)
        invalid = Path(self.temp.name) / "not-a-database.sqlite3"
        invalid.write_text("This is fictional invalid backup data.", encoding="utf-8")
        self.assertNotEqual(self.cli("restore", "--source", invalid, "--confirm").returncode, 0)
        self.assertEqual(Path(self.database).read_bytes(), baseline)

    def test_restore_refuses_when_service_lock_exists(self):
        snapshot = self.backup()
        lock = Path(self.database + ".running")
        lock.write_text("12345", encoding="ascii")
        result = self.cli("restore", "--source", snapshot, "--confirm")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(lock.is_file())

    def test_restore_does_not_resurrect_post_snapshot_sessions_or_tokens(self):
        # Capture a v1 snapshot, then issue a v2 browser session. A restore that
        # merely increments snapshot v1 to v2 would authenticate the old cookie.
        response = self.post("/admin/integrations", {"name": "Fictional restore token", "expires_in_days": "30"})
        token = re.search(r"staff_[A-Za-z0-9_-]{40,}", response.get_data(as_text=True)).group(0)
        snapshot = self.backup()
        changed = self.post("/account/password", {
            "old_password": self.PASSWORD, "password": "Fictional-after-snapshot-password-7!",
            "password_confirm": "Fictional-after-snapshot-password-7!",
        })
        self.assertIn(changed.status_code, (302, 303))
        self.assertEqual(self.client.get("/staff").status_code, 200)
        result = self.cli("restore", "--source", snapshot, "--confirm")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(self.client.get("/staff").status_code, (302, 303, 401))
        self.assertEqual(self.client.get("/api/v1/staff", headers={"Authorization": "Bearer " + token}).status_code, 401)


if __name__ == "__main__":
    unittest.main()
