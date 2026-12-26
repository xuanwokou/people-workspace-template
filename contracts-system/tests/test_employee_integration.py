"""Local protocol/identity/migration tests. All identities and tokens are fictional."""

from contextlib import contextmanager
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flask import Flask, g, jsonify
from models import db, Contract, PersonnelDocument
from migration import migrate_database
from contract_routes import contract_bp
from document_routes import document_bp
from dashboard_routes import dashboard_bp
from employee_service import StaffServiceError, staff_directory

TOKEN = "staff_" + "fictional_test_token_material_" * 2
ID1, ID2 = str(UUID(int=1)), str(UUID(int=2))


def raw_employee(identifier=ID1, code="FICTIONAL-001", **extra):
    return {
        "id": identifier,
        "staff_id": code,
        "full_name": "Fictional Staff " + code,
        "department": "Fictional Department",
        "position": "Fictional Position",
        "status": "A renamed active label",
        "status_code": "active",
        "email": "must-not-cross-the-adapter@example.test",
        "phone": "PRIVATE-TEST-ONLY",
        **extra,
    }


@contextmanager
def staff_server(responder):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append((self.path, self.headers.get("Authorization")))
            result = responder(self.path)
            if isinstance(result, tuple):
                status, value, headers = result
            else:
                status, value, headers = 200, result, {}
            delay = headers.pop("test-delay", 0)
            if delay:
                time.sleep(delay)
            body = value if isinstance(value, bytes) else json.dumps(value).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", headers.pop("Content-Type", "application/json"))
                self.send_header("Content-Length", headers.pop("Content-Length", str(len(body))))
                for name, content in headers.items():
                    self.send_header(name, content)
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def snapshot(rows, page=1, total=None):
    total = len(rows) if total is None else total
    return {
        "data": rows,
        "pagination": {
            "page": page,
            "per_page": 100,
            "total": total,
            "pages": max(1, (total + 99) // 100),
        },
    }


class IntegrationCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix=".tmp-integration-", dir=Path(__file__).parent
        )
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "personnel.sqlite3"
        self.app = Flask("integration-test", instance_path=self.temp.name)
        self.app.config.update(
            PROFILE=SimpleNamespace(
                expiry_days=30,
                contract_types=("Fixed-term", "Other"),
                document_types=("Code of Conduct", "Education Certificate"),
            ),
            TESTING=True,
            SECRET_KEY="fictional-test-only",
            SQLALCHEMY_DATABASE_URI="sqlite:///" + str(self.database),
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            STAFF_API_TOKEN=TOKEN,
            STAFF_API_TIMEOUT=0.5,
        )
        db.init_app(self.app)
        self.app.register_blueprint(contract_bp)
        self.app.register_blueprint(document_bp)
        self.app.register_blueprint(dashboard_bp)

        @self.app.before_request
        def fixture_user():
            g.current_user = SimpleNamespace(role="Admin")

        @self.app.errorhandler(StaffServiceError)
        def unavailable(error):
            return jsonify(error=str(error)), 503

        with self.app.app_context():
            migrate_database(self.app)
        self.addCleanup(self.dispose)
        self.client = self.app.test_client()

    def dispose(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()

    def use_server(self, responder):
        context = staff_server(responder)
        url, calls = context.__enter__()
        self.addCleanup(lambda: context.__exit__(None, None, None))
        self.app.config["STAFF_API_URL"] = url
        return calls

    def employee_source(self, rows):
        def respond(path):
            parsed = urlsplit(path)
            if parsed.path == "/api/v1/staff":
                page = int(parse_qs(parsed.query).get("page", ["1"])[0])
                return snapshot(rows[(page - 1) * 100 : page * 100], page, len(rows))
            identifier = parsed.path.rsplit("/", 1)[-1]
            row = next((r for r in rows if r["id"] == identifier), None)
            return {"data": row} if row else (404, {"error": {"code": 404}}, {})

        return self.use_server(respond)

    def contract_payload(self, **extra):
        return {
            "contract_number": "FICTIONAL-CONTRACT-001",
            "staff_uuid": ID1,
            "contract_type": "Fixed-term",
            "start_date": "2026-11-23",
            **extra,
        }


class ConsumerProtocolTests(IntegrationCase):
    def test_full_pagination_projection_request_cache_and_machine_status(self):
        rows = [raw_employee(str(UUID(int=i + 1)), f"FICTIONAL-{i+1:03}") for i in range(101)]
        calls = self.employee_source(rows)
        with self.app.test_request_context():
            employees = staff_directory().all()
            self.assertEqual(len(employees), 101)
            self.assertEqual(
                set(employees[0]),
                {"id", "staff_id", "name", "department", "position", "status", "status_code"},
            )
            self.assertEqual(staff_directory().statistics()["total_employees"], 101)
            self.assertEqual(staff_directory().statistics()["active_employees"], 101)
            self.assertEqual(staff_directory().get(ID1)["id"], ID1)
            self.assertEqual(len(calls), 2)
            self.assertEqual(
                len(staff_directory().search("fictional-001", "Fictional Department", "active")), 1
            )
            employees[0]["staff_id"] = "MUTATED-CALLER-COPY"
            self.assertNotEqual(staff_directory().get(ID1)["staff_id"], "MUTATED-CALLER-COPY")
        self.assertTrue(all(header == "Bearer " + TOKEN for _, header in calls))
        with self.app.test_request_context():
            staff_directory().all()
        self.assertEqual(len(calls), 4)

    def test_detail_requires_uuid_and_only_real_404_is_missing(self):
        calls = self.employee_source([raw_employee()])
        with self.app.test_request_context():
            self.assertIsNone(staff_directory().get("FICTIONAL-001"))
            self.assertEqual(calls, [])
            self.assertEqual(staff_directory().get(ID1)["name"], "Fictional Staff FICTIONAL-001")
            self.assertIsNone(staff_directory().get(ID2))
            self.assertIsNone(staff_directory().get(ID2))
        self.assertEqual(len(calls), 2)

    def test_token_file_and_proxy_environment_do_not_change_destination(self):
        calls = self.employee_source([])
        token_file = Path(self.temp.name) / "private-token"
        token_file.write_text(TOKEN + "\n", encoding="ascii")
        self.app.config.update(STAFF_API_TOKEN="", STAFF_API_TOKEN_FILE=str(token_file))
        with patch.dict(
            "os.environ",
            {
                "HTTP_PROXY": "http://127.0.0.1:1",
                "HTTPS_PROXY": "http://127.0.0.1:1",
                "NO_PROXY": "",
            },
        ):
            with self.app.test_request_context():
                self.assertEqual(staff_directory().all(), [])
        self.assertEqual(len(calls), 1)

    def test_no_token_never_falls_back_to_samples(self):
        calls = self.employee_source([])
        self.app.config.update(
            STAFF_API_TOKEN="", STAFF_API_TOKEN_FILE=str(Path(self.temp.name) / "absent")
        )
        with self.app.test_request_context(), self.assertRaises(StaffServiceError):
            staff_directory().all()
        self.assertEqual(calls, [])

    def test_error_redirect_oversize_and_invalid_envelopes_fail_closed(self):
        invalid = [
            (401, {"error": "fictional secret response"}, {}),
            (500, {}, {}),
            (302, b"", {"Location": "http://127.0.0.1:1/steal"}),
            (200, [], {}),
            (200, snapshot([raw_employee(full_name=None)]), {}),
            (200, snapshot([raw_employee(id="not-a-uuid")]), {}),
            (200, b'{"data":[],"data":[]}', {}),
            (200, b"<html>private error</html>", {"Content-Type": "text/html"}),
            (200, b"{}", {"Content-Length": str(1024 * 1024 + 1)}),
        ]
        for response in invalid:
            with self.subTest(kind=response[0]):
                calls = self.use_server(lambda path, response=response: response)
                with (
                    self.app.test_request_context(),
                    self.assertRaises(StaffServiceError) as caught,
                ):
                    staff_directory().all()
                self.assertEqual(
                    str(caught.exception), "Staff service unavailable. Try again later."
                )
                self.assertNotIn(TOKEN, str(caught.exception))
                self.assertEqual(len(calls), 1)

    def test_wrong_detail_identity_and_unstable_pagination_are_rejected(self):
        self.use_server(lambda path: {"data": raw_employee(ID2)})
        with self.app.test_request_context(), self.assertRaises(StaffServiceError):
            staff_directory().get(ID1)
        rows = [raw_employee(str(UUID(int=i + 1)), f"FICTIONAL-{i+1:03}") for i in range(100)]
        for second in (snapshot([rows[0]], 2, 101), snapshot([raw_employee(ID2, "OTHER")], 2, 102)):
            self.use_server(
                lambda path, second=second: snapshot(rows, 1, 101) if "page=1&" in path else second
            )
            with self.app.test_request_context(), self.assertRaises(StaffServiceError):
                staff_directory().all()

    def test_socket_timeout_is_bounded_and_sanitized(self):
        self.app.config["STAFF_API_TIMEOUT"] = 0.05
        self.use_server(lambda path: (200, snapshot([]), {"test-delay": 0.25}))
        start = time.monotonic()
        with self.app.test_request_context(), self.assertRaises(StaffServiceError):
            staff_directory().all()
        self.assertLess(time.monotonic() - start, 1)


class StableIdentityRouteTests(IntegrationCase):
    def test_custom_policy_filters_new_types_and_preserves_retired_type(self):
        self.employee_source([raw_employee()])
        profile = self.app.config["PROFILE"]
        profile.contract_types = ("Trial",)
        profile.expiry_days = 4
        data = self.contract_payload(
            contract_type="Trial",
            start_date=date.today().isoformat(),
            end_date=(date.today() + timedelta(days=5)).isoformat(),
        )
        created = self.client.post("/api/contracts", json=data)
        self.assertEqual(created.status_code, 201)
        contract = created.get_json()["contract"]
        self.assertEqual(contract["status"], "Active")
        profile.expiry_days = 5
        profile.contract_types = ("Service",)
        self.assertEqual(self.client.get("/api/contract-stats").get_json()["expiring_soon"], 1)
        self.assertEqual(
            self.client.post(
                "/api/contracts", json={**data, "contract_number": "OTHER"}
            ).status_code,
            400,
        )
        route = f"/api/contracts/{contract['id']}"
        self.assertEqual(
            self.client.put(route, json={**data, "notes": "Confirmed"}).status_code, 200
        )
        self.assertEqual(
            self.client.put(route, json={**data, "contract_type": "Unknown"}).status_code, 400
        )
        self.assertEqual(
            self.client.put(route, json={**data, "contract_type": "Service"}).status_code, 200
        )

    def test_contract_and_document_attachments_are_private_and_removed(self):
        self.employee_source([raw_employee()])
        contract = self.client.post("/api/contracts", json=self.contract_payload()).get_json()[
            "contract"
        ]
        pdf = b"%PDF-test-content"

        def upload():
            return (io.BytesIO(pdf), "合同.pdf")

        route = f"/api/contracts/{contract['id']}"
        invalid = self.client.post(
            route + "/upload", data={"file": (io.BytesIO(b"invalid"), "test.pdf")}
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(
            self.client.post(route + "/upload", data={"file": upload()}).status_code, 201
        )
        with self.client.get(route + "/download") as response:
            self.assertEqual(response.get_data(), pdf)
        self.assertEqual(self.client.delete(route + "/file").status_code, 200)
        self.assertEqual(self.client.get(route + "/download").status_code, 404)
        profile = self.app.config["PROFILE"]
        profile.document_types = ("Project form",)
        data = {"staff_uuid": ID1, "document_type": "Project form"}
        invalid = self.client.post(
            "/api/documents", data={**data, "document_type": "Other", "file": upload()}
        )
        self.assertEqual(invalid.status_code, 400)
        result = self.client.post("/api/documents", data={**data, "file": upload()})
        document = result.get_json()["document"]
        self.assertEqual(document["filename"], "合同.pdf")
        route = f"/api/documents/{document['id']}"
        with self.client.get(route + "/download") as response:
            self.assertEqual(response.get_data(), pdf)
        self.assertEqual(self.client.delete(route).status_code, 200)
        self.assertEqual(list(Path(self.temp.name).rglob("*.pdf")), [])

    def test_contract_follows_uuid_after_display_code_change_and_reuse(self):
        rows = [raw_employee()]
        calls = self.employee_source(rows)
        created = self.client.post(
            "/api/contracts", json=self.contract_payload(staff_id="FORGED-DISPLAY-CODE")
        )
        self.assertEqual(created.status_code, 201, created.get_json())
        record = created.get_json()["contract"]
        self.assertEqual(record["staff_id"], "FICTIONAL-001")
        self.assertEqual(record["staff_uuid"], ID1)
        self.assertEqual(len(calls), 1)
        rows[0]["staff_id"] = "CHANGED-" + "X" * 36
        rows.append(raw_employee(ID2, "FICTIONAL-001"))
        detail = self.client.get("/api/contracts/" + str(record["id"])).get_json()
        self.assertEqual(detail["staff_uuid"], ID1)
        self.assertEqual(detail["staff_id"], rows[0]["staff_id"])
        self.assertEqual(detail["staff_id_snapshot"], "FICTIONAL-001")
        self.assertTrue(detail["employee_resolved"])
        self.assertEqual(
            self.client.get("/api/contracts", query_string={"staff_uuid": ID2}).get_json(), []
        )
        self.assertEqual(
            len(self.client.get("/api/contracts", query_string={"staff_uuid": ID1}).get_json()), 1
        )
        self.assertEqual(
            self.client.get(
                "/api/contracts", query_string={"staff_id": "FICTIONAL-001"}
            ).status_code,
            400,
        )

    def test_new_writes_require_uuid_and_outage_makes_no_contract(self):
        self.employee_source([raw_employee()])
        invalid = self.contract_payload()
        invalid.pop("staff_uuid")
        invalid["staff_id"] = "FICTIONAL-001"
        self.assertEqual(self.client.post("/api/contracts", json=invalid).status_code, 400)
        self.use_server(lambda path: (401, {}, {}))
        self.assertEqual(
            self.client.post("/api/contracts", json=self.contract_payload()).status_code, 503
        )
        with self.app.app_context():
            self.assertEqual(db.session.query(Contract).count(), 0)

    def test_legacy_history_remains_unresolved_without_any_display_code_guess(self):
        self.app.config.update(
            STAFF_API_TOKEN="", STAFF_API_TOKEN_FILE=str(Path(self.temp.name) / "absent")
        )
        with self.app.app_context():
            record = Contract(
                contract_number="OLD-FICTIONAL",
                staff_id="FICTIONAL-001",
                contract_type="Legacy original type",
                start_date=date(2026, 1, 1),
            )
            db.session.add(record)
            db.session.commit()
            identifier = record.id
        detail = self.client.get("/api/contracts/" + str(identifier))
        self.assertEqual(detail.status_code, 200)
        self.assertFalse(detail.get_json()["employee_resolved"])
        self.assertEqual(detail.get_json()["identity_state"], "legacy_unbound")
        self.assertIsNone(detail.get_json()["staff_uuid"])
        self.assertEqual(self.client.get("/api/contracts").status_code, 200)
        self.assertEqual(
            self.client.post(
                f"/api/contracts/{identifier}/upload",
                data={"file": (io.BytesIO(b"%PDF-test"), "signed.pdf")},
            ).status_code,
            409,
        )

    def test_document_uuid_categories_and_filename_do_not_imply_verification(self):
        rows = [raw_employee()]
        self.employee_source(rows)
        self.assertEqual(
            self.client.get("/api/document-types").get_json(),
            ["Code of Conduct", "Education Certificate"],
        )
        response = self.client.post(
            "/api/documents",
            data={
                "staff_uuid": ID1,
                "document_type": "Code of Conduct",
                "file": (io.BytesIO(b"%PDF-fictional-test"), "verified-signed.pdf"),
            },
        )
        self.assertEqual(response.status_code, 201, response.get_json())
        record = response.get_json()["document"]
        self.assertEqual(record["staff_uuid"], ID1)
        self.assertNotIn("verified", record)
        self.assertNotIn("status", record)
        rows[0]["staff_id"] = "RENAMED-FICTIONAL"
        current = self.client.get("/api/documents/" + str(record["id"])).get_json()
        self.assertEqual(current["staff_id"], "RENAMED-FICTIONAL")
        self.assertEqual(current["staff_id_snapshot"], "FICTIONAL-001")
        self.assertEqual(
            len(self.client.get("/api/documents", query_string={"staff_uuid": ID1}).get_json()), 1
        )
        invalid = self.client.post(
            "/api/documents",
            data={
                "staff_id": "FICTIONAL-001",
                "document_type": "Code of Conduct",
                "file": (io.BytesIO(b"%PDF-test"), "test.pdf"),
            },
        )
        self.assertEqual(invalid.status_code, 400)

    def test_dashboard_uses_machine_status_and_uuid_alerts(self):
        self.employee_source(
            [
                raw_employee(),
                raw_employee(ID2, "FICTIONAL-002", status="On leave", status_code="leave"),
            ]
        )
        with self.app.app_context():
            db.session.add(
                Contract(
                    contract_number="FICTIONAL-EXPIRY",
                    staff_uuid=ID1,
                    staff_id="OLD-CODE",
                    contract_type="Separate contract type",
                    start_date=date(2026, 1, 1),
                    end_date=date(2026, 1, 2),
                )
            )
            db.session.commit()
        payload = self.client.get("/api/dashboard").get_json()
        self.assertEqual(payload["employees"]["active"], 1)
        self.assertEqual(payload["employees"]["non_active"], 1)
        self.assertEqual(payload["expired_contracts"][0]["staff_uuid"], ID1)
        self.assertEqual(payload["expired_contracts"][0]["staff_id"], "FICTIONAL-001")


class LegacyMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix=".tmp-migration-", dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "legacy.sqlite3"
        connection = sqlite3.connect(self.path)
        try:
            connection.executescript(
                """CREATE TABLE contracts(id INTEGER PRIMARY KEY,contract_number VARCHAR(50) UNIQUE NOT NULL,
              staff_id VARCHAR(20) NOT NULL,contract_type VARCHAR(100) NOT NULL,start_date DATE NOT NULL,end_date DATE,
              file_name VARCHAR(255),file_path VARCHAR(500),notes TEXT,created_at DATETIME NOT NULL,updated_at DATETIME NOT NULL);
              CREATE TABLE personnel_documents(id INTEGER PRIMARY KEY,staff_id VARCHAR(20) NOT NULL,filename VARCHAR(255) NOT NULL,
              document_type VARCHAR(100) NOT NULL,file_path VARCHAR(500),notes TEXT,uploaded_at DATETIME NOT NULL);
              INSERT INTO contracts VALUES(1,'FICTIONAL-LEGACY','FICTIONAL-001','Legacy contract type','2026-01-01',NULL,NULL,NULL,'old note','2026-01-01','2026-01-01');
              INSERT INTO personnel_documents VALUES(1,'FICTIONAL-001','legacy.pdf','Identification',NULL,'old note','2026-01-01');
              PRAGMA user_version=1;"""
            )
            connection.commit()
        finally:
            connection.close()
        self.app = Flask("migration-test", instance_path=self.temp.name)
        self.app.config.update(
            SQLALCHEMY_DATABASE_URI="sqlite:///" + str(self.path),
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
        )
        db.init_app(self.app)
        self.addCleanup(self.dispose)

    def dispose(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()

    def test_additive_upgrade_preserves_rows_unbound_and_retains_backup_once(self):
        with self.app.app_context():
            result = migrate_database(self.app)
            self.assertTrue(result["backup"])
            self.assertFalse(migrate_database(self.app)["upgraded"])
            contract = db.session.get(Contract, 1)
            self.assertIsNone(contract.staff_uuid)
            self.assertEqual(contract.staff_id, "FICTIONAL-001")
            self.assertEqual(contract.contract_type, "Legacy contract type")
            self.assertIsNone(db.session.get(PersonnelDocument, 1).staff_uuid)
            contract.staff_uuid = ID1
            contract.staff_id = "X" * 50
            db.session.commit()
            self.assertEqual(db.session.get(Contract, 1).staff_id, "X" * 50)
        backups = list((self.path.parent / "backups").glob("*.sqlite3"))
        self.assertEqual(len(backups), 1)
        connection = sqlite3.connect(backups[0])
        try:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertNotIn(
                "staff_uuid", {r[1] for r in connection.execute("PRAGMA table_info(contracts)")}
            )
            self.assertEqual(
                connection.execute("SELECT staff_id FROM contracts").fetchone()[0], "FICTIONAL-001"
            )
        finally:
            connection.close()

    def test_future_schema_is_rejected_without_changing_rows_or_backing_up(self):
        connection = sqlite3.connect(self.path)
        try:
            connection.execute("PRAGMA user_version=999")
            connection.commit()
        finally:
            connection.close()
        with self.app.app_context(), self.assertRaises(RuntimeError):
            migrate_database(self.app)
        self.assertFalse((self.path.parent / "backups").exists())


if __name__ == "__main__":
    unittest.main()
