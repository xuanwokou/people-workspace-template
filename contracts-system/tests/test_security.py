"""Local security regressions. Every account, employee and file is fictional."""

from datetime import timedelta
from pathlib import Path
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import create_app
from auth_routes import create_initial_admin
from employee_service import StaffServiceError
from models import User, PersonnelDocument, db
from werkzeug.security import generate_password_hash

PASSWORD = "Fictional-private-password-649!"
STAFF_UUID = "14ea313d-d8b6-4aa8-a404-2b88ece3d6b3"


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix=".security-", dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        self.apps = []
        self.addCleanup(self.dispose_apps)
        self.instance = Path(self.temp.name) / "instance"
        self.app = create_app(
            {
                "TESTING": True,
                "INSTANCE_PATH": str(self.instance),
                "SQLALCHEMY_DATABASE_URI": "sqlite:///"
                + (self.instance / "security.sqlite3").as_posix(),
                "SECRET_KEY": "",
                "STAFF_API_TOKEN": "staff_" + "fictional" * 6,
            }
        )
        self.apps.append(self.app)
        self.client = self.app.test_client()
        with self.app.app_context():
            create_initial_admin(
                dict(
                    username="admin",
                    full_name="Fictional Administrator",
                    email="fictional.admin@example.test",
                    password=PASSWORD,
                )
            )
            for role in ("HR", "Viewer"):
                # Test-only fast hashes keep this small suite fast. Production
                # account creation always uses the model's default secure hash.
                user = User(
                    username=role.lower(),
                    full_name="Fictional " + role,
                    email="fictional." + role.lower() + "@example.test",
                    role=role,
                    is_active=True,
                    password_hash=generate_password_hash(PASSWORD, method="pbkdf2:sha256:1000"),
                )
                db.session.add(user)
            db.session.commit()

    def dispose_apps(self):
        # SQLite connection pools must release file handles before Windows
        # removes this test's private temporary directory.
        for app in reversed(self.apps):
            with app.app_context():
                db.session.remove()
                db.engine.dispose()

    def token(self, client=None):
        return (client or self.client).get("/api/auth/csrf").get_json()["csrf_token"]

    def login(self, username="admin", client=None):
        client = client or self.client
        token = self.token(client)
        response = client.post(
            "/api/auth/login",
            json=dict(username=username, password=PASSWORD),
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 200)
        return response.get_json()["csrf_token"]

    def test_import_has_no_application_database_or_key_side_effect(self):
        target = Path(self.temp.name) / "never-created"
        env = dict(os.environ, CONTRACTS_INSTANCE_PATH=str(target))
        result = subprocess.run(
            [sys.executable, "-c", "import app, auth_routes, permissions, create_users, manage"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.exists())

    def test_random_secret_persists_and_health_discloses_only_service(self):
        key = self.app.secret_key
        self.assertGreaterEqual(len(key), 64)
        second = create_app(
            {
                "TESTING": True,
                "INSTANCE_PATH": str(self.instance),
                "SQLALCHEMY_DATABASE_URI": self.app.config["SQLALCHEMY_DATABASE_URI"],
                "SECRET_KEY": "",
            }
        )
        self.apps.append(second)
        self.assertEqual(second.secret_key, key)
        self.assertEqual(
            self.client.get("/health").get_json(), {"status": "ok", "service": "contracts"}
        )
        self.assertNotEqual(self.app.config["SESSION_COOKIE_NAME"], "staff_session")

    def test_setup_is_local_csrf_protected_and_closes_after_first_account(self):
        self.assertEqual(self.client.get("/setup").status_code, 404)
        fresh_path = Path(self.temp.name) / "fresh"
        fresh = create_app(
            {
                "TESTING": True,
                "INSTANCE_PATH": str(fresh_path),
                "SECRET_KEY": "",
                "SQLALCHEMY_DATABASE_URI": "sqlite:///" + (fresh_path / "fresh.sqlite3").as_posix(),
            }
        )
        self.apps.append(fresh)
        client = fresh.test_client()
        self.assertEqual(
            client.get("/setup", environ_base={"REMOTE_ADDR": "203.0.113.1"}).status_code, 403
        )
        self.assertEqual(
            client.get("/setup", headers={"Host": "untrusted.invalid"}).status_code, 403
        )
        fields = dict(
            username="newadmin",
            full_name="Fictional First Administrator",
            email="fictional.first@example.test",
            password=PASSWORD,
            password_confirm=PASSWORD,
        )
        self.assertEqual(client.post("/setup", data=fields).status_code, 403)
        page = client.get("/setup").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        response = client.post("/setup", data={**fields, "csrf_token": token})
        self.assertIn(response.status_code, (302, 303))
        self.assertNotIn(PASSWORD, response.get_data(as_text=True))
        self.assertEqual(client.get("/setup").status_code, 404)
        self.assertEqual(
            client.post("/setup", data={**fields, "csrf_token": token}).status_code, 404
        )
        with fresh.app_context():
            self.assertEqual(User.query.count(), 1)

    def test_anonymous_protected_api_and_login_csrf(self):
        self.assertEqual(self.client.get("/api/contracts").status_code, 401)
        self.assertEqual(self.client.get("/api/documents/1/download").status_code, 401)
        self.assertEqual(
            self.client.post(
                "/api/auth/login", json=dict(username="admin", password=PASSWORD)
            ).status_code,
            403,
        )
        self.assertEqual(self.client.post("/api/contracts", json={}).status_code, 401)
        self.assertIn("csrf-token", self.client.get("/login").get_data(as_text=True))

    def test_viewer_cannot_mutate_or_read_private_documents_or_manage_users(self):
        token = self.login("viewer")
        self.assertEqual(self.client.get("/api/contracts").status_code, 200)
        for url in (
            "/documents",
            "/documents/upload",
            "/api/documents",
            "/api/documents/1/download",
            "/api/contracts/1/download",
            "/api/users",
            "/settings",
            "/contracts/add",
        ):
            self.assertEqual(self.client.get(url).status_code, 403, url)
        for method, url in (
            ("POST", "/api/contracts"),
            ("DELETE", "/api/contracts/1"),
            ("DELETE", "/api/documents/1"),
            ("POST", "/api/documents"),
        ):
            self.assertEqual(
                self.client.open(
                    url, method=method, json={}, headers={"X-CSRF-Token": token}
                ).status_code,
                403,
            )

    def test_hr_can_manage_business_but_cannot_manage_accounts(self):
        token = self.login("hr")
        self.assertEqual(self.client.get("/api/documents").status_code, 200)
        self.assertEqual(self.client.get("/api/document-types").status_code, 200)
        self.assertEqual(self.client.get("/api/users").status_code, 403)
        self.assertEqual(self.client.post("/api/contracts", json={}).status_code, 403)
        # Correct CSRF passes permission checking; incomplete business data fails validation.
        self.assertEqual(
            self.client.post(
                "/api/contracts", json={}, headers={"X-CSRF-Token": token}
            ).status_code,
            400,
        )

    def test_admin_operations_and_logout_require_current_csrf(self):
        old = self.token()
        token = self.login()
        self.assertEqual(self.client.get("/api/users").status_code, 200)
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 403)
        self.assertEqual(
            self.client.post("/api/auth/logout", headers={"X-CSRF-Token": old}).status_code, 403
        )
        self.assertEqual(
            self.client.post("/api/auth/logout", headers={"X-CSRF-Token": token}).status_code, 200
        )
        self.assertEqual(self.client.get("/api/users").status_code, 401)

    def test_disabled_and_reset_accounts_lose_existing_sessions(self):
        viewer = self.app.test_client()
        self.login("viewer", viewer)
        token = self.login()
        with self.app.app_context():
            viewer_id = User.query.filter_by(username="viewer").first().id
        response = self.client.post(
            f"/api/users/{viewer_id}/reset-password",
            json={"password": "Fictional-reset-password-864!"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(viewer.get("/api/contracts").status_code, 401)
        hr = self.app.test_client()
        self.login("hr", hr)
        with self.app.app_context():
            hr_id = User.query.filter_by(username="hr").first().id
        response = self.client.patch(
            f"/api/users/{hr_id}/status", json={"is_active": False}, headers={"X-CSRF-Token": token}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(hr.get("/api/contracts").status_code, 401)

    def test_expired_session_rejected(self):
        self.login()
        self.app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(seconds=-1)
        self.assertEqual(self.client.get("/api/contracts").status_code, 401)

    def test_private_upstream_fields_are_removed_and_outage_is_sanitized(self):
        self.login("viewer")
        raw = dict(
            id=STAFF_UUID,
            staff_id="FICTIONAL-STAFF",
            full_name="Fictional Employee",
            department="Fictional Department",
            position="Fictional Position",
            status="Active",
            status_code="active",
            email="private.contact@example.test",
            phone="PRIVATE-PHONE-SENTINEL",
            date_of_birth="PRIVATE-DOB-SENTINEL",
            current_address="PRIVATE-ADDRESS-SENTINEL",
        )
        envelope = dict(data=[raw], pagination=dict(page=1, pages=1, per_page=100, total=1))
        with patch("employee_service._request_json", return_value=envelope):
            response = self.client.get("/api/employees")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.get_json()[0]),
            {"id", "staff_id", "name", "department", "position", "status", "status_code"},
        )
        self.assertNotIn("PRIVATE-", response.get_data(as_text=True))
        self.assertNotIn("private.contact", response.get_data(as_text=True))
        with patch("employee_service._request_json", side_effect=StaffServiceError()):
            response = self.client.get("/api/employees")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["code"], "STAFF_SERVICE_UNAVAILABLE")
        self.assertNotIn(self.app.config["STAFF_API_TOKEN"], response.get_data(as_text=True))

    def test_invalid_private_file_path_does_not_escape_upload_directory(self):
        self.login()
        outside = self.instance / "private-sentinel.txt"
        outside.write_text("FICTIONAL-PRIVATE-FILE-SENTINEL", encoding="utf-8")
        with self.app.app_context():
            document = PersonnelDocument(
                staff_uuid=STAFF_UUID,
                staff_id="FICTIONAL-STAFF",
                filename="fictional.pdf",
                document_type="Identification",
                file_path="../private-sentinel.txt",
            )
            db.session.add(document)
            db.session.commit()
            document_id = document.id
        response = self.client.get(f"/api/documents/{document_id}/download")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("FICTIONAL-PRIVATE-FILE-SENTINEL", response.get_data(as_text=True))

    def test_cookie_cannot_be_reused_in_another_database(self):
        self.login()
        other_path = Path(self.temp.name) / "other-instance"
        other = create_app(
            {
                "TESTING": True,
                "INSTANCE_PATH": str(other_path),
                "SQLALCHEMY_DATABASE_URI": "sqlite:///" + (other_path / "other.sqlite3").as_posix(),
                "SECRET_KEY": self.app.secret_key,
            }
        )
        self.apps.append(other)
        with self.app.app_context():
            original = User.query.filter_by(username="admin").first()
            copied = dict(
                username=original.username,
                full_name=original.full_name,
                email=original.email,
                password_hash=original.password_hash,
                role=original.role,
                is_active=True,
                updated_at=original.updated_at,
            )
        with other.app_context():
            db.session.add(User(**copied))
            db.session.commit()
        cookie = self.client.get_cookie(self.app.config["SESSION_COOKIE_NAME"])
        client = other.test_client()
        client.set_cookie(other.config["SESSION_COOKIE_NAME"], cookie.value, domain="localhost")
        self.assertEqual(client.get("/api/contracts").status_code, 401)


if __name__ == "__main__":
    unittest.main()
