"""Real HTTP acceptance checks against two disposable local applications."""
import hashlib
from contextlib import closing
import http.cookiejar
import io
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPCookieProcessor, ProxyHandler, Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workspace import provision_token, recover_staff_lock, main as workspace_main


def free_port():
    with socket.socket() as connection:
        connection.bind(('127.0.0.1', 0))
        return connection.getsockname()[1]


class Browser:
    def __init__(self, base):
        self.base = base
        self.client = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(self, path, *, method='GET', data=None, headers=None):
        if isinstance(data, dict):
            data = json.dumps(data).encode()
            headers = {'Content-Type': 'application/json', **(headers or {})}
        request = Request(self.base + path, method=method, data=data, headers=headers or {})
        try:
            response = self.client.open(request, timeout=15)
        except HTTPError as error:
            response = error
        with response:
            raw = response.read()
            content = json.loads(raw) if 'application/json' in response.headers.get('Content-Type', '') else raw
            return response.status, content

    def form(self, path, values):
        return self.request(path, method='POST', data=urlencode(values).encode(),
                            headers={'Content-Type': 'application/x-www-form-urlencoded'})

    def csrf(self, path):
        status, html = self.request(path)
        if status != 200:
            raise AssertionError(f'{path}: {status}')
        matches = re.findall(rb'name="csrf_token"\s+value="([^"]+)"', html)
        if not matches:
            matches = re.findall(rb'name="csrf-token"\s+content="([^"]+)"', html)
        if not matches:
            raise AssertionError(f'No CSRF token on {path}')
        return matches[0].decode()

    def upload(self, path, values, csrf):
        boundary = '----StaffJointTestBoundary'
        pieces = []
        for key, value in values.items():
            pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
        pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="fictional.pdf"\r\nContent-Type: application/pdf\r\n\r\n'.encode())
        pieces.append(b'%PDF-1.4\n% Fictional test attachment\n%%EOF\n')
        pieces.append(f'\r\n--{boundary}--\r\n'.encode())
        return self.request(path, method='POST', data=b''.join(pieces), headers={
            'Content-Type': f'multipart/form-data; boundary={boundary}', 'X-CSRF-Token': csrf})


class JointWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='.tmp-joint-', dir=Path(__file__).parent)
        cls.directory = Path(cls.temp.name)
        cls.children, cls.logs = [], []
        cls.staff_port, cls.contract_port = free_port(), free_port()
        cls.database = cls.directory / 'staff.sqlite3'
        cls.staff_python = Path(sys.executable)
        cls.contract_python = Path(sys.executable)
        cls.env = {k: v for k, v in os.environ.items() if not k.startswith(("STAFF_", "CONTRACTS_"))}
        cls.env["PYTHONDONTWRITEBYTECODE"] = "1"
        cls.env["WORKSPACE_CONFIG"] = str(ROOT / "defaults.json")
        cls.env.update(STAFF_DATABASE=str(cls.database), STAFF_SECRET_KEY='joint-staff-fixture-only',
                       STAFF_SESSION_COOKIE_NAME='joint_staff_test',
                       CONTRACTS_INSTANCE_PATH=str(cls.directory / 'contract'),
                       CONTRACTS_SECRET_KEY='joint-contract-fixture-only-32-characters-secret',
                       STAFF_API_URL=f'http://127.0.0.1:{cls.staff_port}',
                       STAFF_WORKSPACE_URL=f'http://127.0.0.1:{cls.staff_port}',
                       STAFF_CONTRACT_WORKSPACE_URL=f'http://127.0.0.1:{cls.contract_port}',
                       STAFF_API_TOKEN_FILE=str(cls.directory / 'staff-api-token'))
        cls.env.pop('STAFF_API_TOKEN', None)
        try:
            subprocess.run([str(cls.staff_python), 'manage.py', 'seed-demo', '--confirm-demo'], cwd=ROOT / 'staff-system',
                           env=cls.env, check=True, capture_output=True)
            cls.start(cls.staff_python, 'staff-system', cls.staff_port)
            cls.staff = Browser(f'http://127.0.0.1:{cls.staff_port}')
            csrf = cls.staff.csrf('/setup')
            status, _ = cls.staff.form('/setup', {'csrf_token': csrf, 'username': 'jointadmin',
                'display_name': 'Fictional Joint Administrator', 'password': 'Joint-test-password-426!',
                'password_confirm': 'Joint-test-password-426!'})
            if status != 200:
                raise AssertionError(f'Staff setup: {status}')
            provision_token(cls.database, cls.directory / 'staff-api-token')
            cls.start(cls.contract_python, 'contracts-system', cls.contract_port)
            cls.contract = Browser(f'http://127.0.0.1:{cls.contract_port}')
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def start(cls, python, folder, port):
        log = (cls.directory / (folder + '.log')).open('wb')
        cls.logs.append(log)
        child = subprocess.Popen([str(python), 'manage.py', 'run', '--host', '127.0.0.1', '--port', str(port)],
                                 cwd=ROOT / folder, env=cls.env, stdout=log, stderr=subprocess.STDOUT)
        cls.children.append(child)
        deadline = time.monotonic() + 30
        browser = Browser(f'http://127.0.0.1:{port}')
        while time.monotonic() < deadline:
            try:
                status, data = browser.request('/health')
                if status == 200:
                    return
            except (URLError, OSError):
                pass
            if child.poll() is not None:
                break
            time.sleep(0.2)
        log.flush()
        raise AssertionError((cls.directory / (folder + '.log')).read_text(errors='replace'))

    @classmethod
    def tearDownClass(cls):
        for child in getattr(cls, 'children', []):
            if child.poll() is None:
                if os.name == 'nt':
                    subprocess.run(['taskkill', '/PID', str(child.pid), '/T', '/F'], capture_output=True)
                else:
                    child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        for log in getattr(cls, 'logs', []):
            log.close()
        if hasattr(cls, 'temp'):
            cls.temp.cleanup()

    def test_01_real_http_identity_files_roles_and_revocation(self):
        contract, staff = self.contract, self.staff
        csrf = contract.csrf('/setup')
        status, _ = contract.form('/setup', {'csrf_token': csrf, 'username': 'jointadmin',
            'full_name': 'Fictional Contract Administrator', 'email': 'jointadmin@example.test',
            'password': 'Joint-test-password-426!', 'password_confirm': 'Joint-test-password-426!'})
        self.assertEqual(status, 200)
        login_csrf = contract.csrf('/login')
        status, auth = contract.request('/api/auth/login', method='POST',
            data={'username': 'jointadmin', 'password': 'Joint-test-password-426!'}, headers={'X-CSRF-Token': login_csrf})
        self.assertEqual(status, 200, auth)
        security = {'X-CSRF-Token': auth['csrf_token']}
        status, employees = contract.request('/api/employees')
        self.assertEqual(status, 200)
        self.assertEqual(len(employees), 16)
        self.assertTrue(all('email' not in row and 'phone' not in row for row in employees))
        employee = employees[0]
        self.assertNotEqual(employee['id'], employee['staff_id'])
        status, result = contract.request('/api/contracts', method='POST', headers=security, data={
            'contract_number': 'JOINT-TEST-001', 'staff_uuid': employee['id'], 'contract_type': 'Fixed-term',
            'start_date': '2026-12-01', 'end_date': '2026-12-20', 'notes': 'Fictional restricted note'})
        self.assertEqual(status, 201, result)
        record_id = result['contract']['id']
        self.assertEqual(result['contract']['staff_uuid'], employee['id'])
        status, result = contract.upload(f'/api/contracts/{record_id}/upload', {}, auth['csrf_token'])
        self.assertEqual(status, 201, result)
        status, body = contract.request(f'/api/contracts/{record_id}/download')
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b'%PDF-'))
        status, result = contract.upload('/api/documents', {'staff_uuid': employee['id'],
            'document_type': 'Code of Conduct'}, auth['csrf_token'])
        self.assertEqual(status, 201, result)
        document_id = result['document']['id']
        self.assertEqual(result['document']['staff_uuid'], employee['id'])
        # Rename through the staff application's authorized form, not a contract-side copy.
        status, _ = staff.form('/login', {'csrf_token': staff.csrf('/login'), 'username': 'jointadmin',
                                        'password': 'Joint-test-password-426!'})
        self.assertEqual(status, 200)
        with closing(sqlite3.connect(self.database)) as db:
            db.row_factory = sqlite3.Row
            record = dict(db.execute('SELECT * FROM staff WHERE id=?', (employee['id'],)).fetchone())
        new_code = 'RENAMED-' + 'A' * 35
        fields = ('staff_id', 'full_name', 'email', 'phone', 'department_id', 'position_id', 'location_id',
                  'employment_type_id', 'status_id', 'start_date', 'supervisor_id', 'version')
        payload = {field: record[field] if record[field] is not None else '' for field in fields}
        payload.update(staff_id=new_code, csrf_token=staff.csrf(f'/staff/{employee["id"]}/edit'))
        status, _ = staff.form(f'/staff/{employee["id"]}/edit', payload)
        self.assertEqual(status, 200)
        status, updated = contract.request(f'/api/contracts/{record_id}')
        self.assertEqual(status, 200)
        self.assertEqual(updated['staff_uuid'], employee['id'])
        self.assertEqual(updated['staff_id'], new_code)
        status, records = contract.request('/api/documents?' + urlencode({'staff_uuid': employee['id']}))
        self.assertEqual(status, 200)
        self.assertEqual(records[0]['staff_id'], new_code)
        # Viewer sees permitted contract metadata, never notes/files or private document endpoints.
        status, result = contract.request('/api/users', method='POST', headers=security, data={
            'username': 'jointviewer', 'full_name': 'Fictional Viewer', 'email': 'viewer@example.test',
            'role': 'Viewer', 'password': 'Joint-viewer-password-426!'})
        self.assertEqual(status, 201, result)
        viewer = Browser(contract.base)
        status, auth_viewer = viewer.request('/api/auth/login', method='POST',
            data={'username': 'jointviewer', 'password': 'Joint-viewer-password-426!'},
            headers={'X-CSRF-Token': viewer.csrf('/login')})
        self.assertEqual(status, 200, auth_viewer)
        self.assertEqual(viewer.request(f'/api/contracts/{record_id}/download')[0], 403)
        self.assertEqual(viewer.request(f'/api/documents/{document_id}/download')[0], 403)
        self.assertEqual(viewer.request(f'/api/contracts/{record_id}', method='DELETE',
            headers={'X-CSRF-Token': auth_viewer['csrf_token']})[0], 403)
        status, permitted = viewer.request(f'/api/contracts/{record_id}')
        self.assertEqual(status, 200)
        self.assertNotIn('notes', permitted)
        self.assertNotIn('file_name', permitted)
        self.assertEqual(contract.request(f'/api/contracts/{record_id}', method='DELETE')[0], 403)
        # Revoke the actual upstream token: no cached/mock employees and no new contracts.
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE api_tokens SET revoked_at='2026-12-03T00:00:00Z'")
        self.assertEqual(contract.request('/api/employees')[0], 503)
        self.assertEqual(contract.request('/api/contracts', method='POST', headers=security, data={
            'contract_number': 'MUST-NOT-EXIST', 'staff_uuid': employee['id'], 'contract_type': 'Fixed-term',
            'start_date': '2026-12-01'})[0], 503)


class LauncherTokenTests(unittest.TestCase):
    def test_confirmed_dead_staff_marker_is_recovered(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            database = Path(folder) / 'staff.sqlite3'
            lock = Path(str(database) + '.running')
            lock.write_text('123456', encoding='ascii')
            with patch('workspace.process_alive', return_value=False):
                self.assertTrue(recover_staff_lock(database))
            self.assertFalse(lock.exists())
            self.assertFalse(database.exists())

    def test_live_unknown_and_invalid_staff_markers_are_preserved(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            database = Path(folder) / 'staff.sqlite3'
            lock = Path(str(database) + '.running')
            for alive in (True, None):
                with self.subTest(process_state=alive):
                    lock.write_text('123456', encoding='ascii')
                    with patch('workspace.process_alive', return_value=alive):
                        with self.assertRaises(ValueError):
                            recover_staff_lock(database)
                    self.assertEqual(lock.read_text(), '123456')
            for content in ('not-a-pid', '0', '-1', str(2**32)):
                with self.subTest(marker=content):
                    lock.write_text(content, encoding='ascii')
                    with self.assertRaises(ValueError):
                        recover_staff_lock(database)
                    self.assertEqual(lock.read_text(), content)

    def test_occupied_old_service_port_never_starts_a_second_server(self):
        with patch.dict(os.environ, {'WORKSPACE_CONFIG': str(ROOT / 'defaults.json')}), \
                patch('workspace.healthy', return_value=False), \
                patch('workspace.port_in_use', return_value=True), \
                patch('workspace.subprocess.Popen') as launch, \
                patch('sys.stderr', new=io.StringIO()) as errors:
            self.assertEqual(workspace_main(['run', '--config', str(ROOT / 'defaults.json')]), 1)
            launch.assert_not_called()
            self.assertIn('Port 5055 is occupied', errors.getvalue())

    def test_token_is_private_hash_only_reused_and_replaced_after_revocation(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            database = Path(folder) / 'staff.sqlite3'
            token = Path(folder) / 'private-token'
            with closing(sqlite3.connect(database)) as connection, connection:
                connection.executescript((ROOT / 'staff-system/schema.sql').read_text(encoding='utf-8'))
                connection.execute("INSERT INTO users(username,display_name,password_hash,role,created_at) VALUES('fixture','Fictional Fixture','unused-fixture-hash','admin','2026-12-03T00:00:00Z')")
            first = provision_token(database, token)
            secret = token.read_text().strip()
            self.assertNotIn(secret, first)
            provision_token(database, token)
            self.assertEqual(token.read_text().strip(), secret)
            with closing(sqlite3.connect(database)) as connection, connection:
                rows = connection.execute('SELECT token_hash FROM api_tokens').fetchall()
                self.assertEqual(rows, [(hashlib.sha256(secret.encode()).hexdigest(),)])
                self.assertNotIn(secret, repr(connection.execute('SELECT * FROM audit_events').fetchall()))
                connection.execute("UPDATE api_tokens SET revoked_at='2026-12-03T00:00:00Z'")
            provision_token(database, token)
            self.assertNotEqual(token.read_text().strip(), secret)
            with closing(sqlite3.connect(database)) as connection, connection:
                self.assertEqual(connection.execute('SELECT count(*) FROM api_tokens WHERE revoked_at IS NULL').fetchone()[0], 1)
                connection.execute('UPDATE users SET active=0')
            with self.assertRaises(ValueError):
                provision_token(database, token)

    def test_invalid_database_does_not_create_accounts(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            missing = Path(folder) / 'missing.sqlite3'
            with self.assertRaises(ValueError):
                provision_token(missing, Path(folder) / 'private-token')
            self.assertFalse(missing.exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
