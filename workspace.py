"""Run or replicate a local staff and contracts workspace."""
import argparse
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.error import URLError
from urllib.request import build_opener, ProxyHandler

from template_core import DEFAULTS, LOCAL, ROOT, WorkspaceProfile
from new_project import ProjectTemplate

TOKEN_NAME = 'Local contracts service'


def stamp(value=None):
    return (value or datetime.now(timezone.utc)).strftime('%Y-%m-%dT%H:%M:%SZ')


def provision_token(database, destination):
    """Issue/reuse a read-only token; never return or print the credential."""
    database, destination = Path(database).resolve(), Path(destination).resolve()
    if not database.is_file():
        raise ValueError('Initialize the staff system and create its administrator first.')
    conn = sqlite3.connect(database, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        if destination.is_file():
            secret = destination.read_text(encoding='ascii').strip()
            digest = hashlib.sha256(secret.encode()).hexdigest()
            row = conn.execute('''SELECT t.id FROM api_tokens t JOIN users u ON u.id=t.created_by
                WHERE t.token_hash=? AND t.name=? AND t.revoked_at IS NULL AND t.expires_at>?
                AND u.active=1 AND u.role='admin' AND u.must_change_password=0''',
                (digest, TOKEN_NAME, stamp())).fetchone()
            if row:
                return 'Existing staff-read credential is valid.'
        owner = conn.execute("SELECT id FROM users WHERE active=1 AND role='admin' AND must_change_password=0 ORDER BY id LIMIT 1").fetchone()
        if not owner:
            raise ValueError('An active staff administrator with a completed password setup is required.')
        destination.parent.mkdir(parents=True, exist_ok=True)
        secret = 'staff_' + secrets.token_urlsafe(32)
        digest = hashlib.sha256(secret.encode()).hexdigest()
        temporary = destination.with_name(destination.name + '.' + secrets.token_hex(8) + '.tmp')
        try:
            with conn:
                conn.execute('''INSERT INTO api_tokens(name,token_hash,created_by,created_at,expires_at)
                    VALUES(?,?,?,?,?)''', (TOKEN_NAME, digest, owner['id'], stamp(),
                    stamp(datetime.now(timezone.utc) + timedelta(days=90))))
                conn.execute('''INSERT INTO audit_events(actor_id,action,changes_json,created_at)
                    VALUES(?,?,?,?)''', (owner['id'], 'integration_token_created',
                    json.dumps({'name': TOKEN_NAME, 'scope': 'staff-read', 'local_workspace': True}), stamp()))
                with temporary.open('x', encoding='ascii') as handle:
                    handle.write(secret + '\n')
                temporary.chmod(0o600)
                os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return 'Created a private staff-read credential (90 days).'
    finally:
        conn.close()


def healthy(url, service):
    try:
        response = build_opener(ProxyHandler({})).open(url + '/health', timeout=1)
        with response:
            body = json.loads(response.read(4096))
            return response.status == 200 and body.get('status') == 'ok' and body.get('service') == service
    except (URLError, OSError, ValueError):
        return False


def port_in_use(port):
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=1):
            return True
    except OSError:
        return False


def process_alive(pid):
    """Return None if access is denied; uncertainty never permits lock removal."""
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False if ctypes.get_last_error() == 87 else None
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                return None
            return code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return None


def recover_staff_lock(database):
    """Remove a stale marker only when its recorded process is definitely dead."""
    lock = Path(str(Path(database).resolve()) + '.running')
    if not lock.exists():
        return False
    if lock.is_symlink():
        raise ValueError('The staff service marker needs operator review.')
    raw = lock.read_bytes()
    try:
        if len(raw) > 32:
            raise ValueError
        owner = int(raw.decode('ascii').strip())
        if not 0 < owner < 2**32:
            raise ValueError
    except (ValueError, UnicodeError):
        raise ValueError('The staff service marker is invalid; review it before restarting.') from None
    if process_alive(owner) is not False:
        raise ValueError('The staff process is still running or cannot be inspected. Stop it before restarting.')
    if lock.read_bytes() != raw:
        raise ValueError('The staff service state changed. Retry the launcher.')
    lock.unlink()
    return True


@dataclass(frozen=True)
class Service:
    name: str
    port: int

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def ready(self):
        return healthy(self.url, self.name)


class Workspace:
    """Own one pair of local services, one data directory and their lifecycle."""

    def __init__(self, config=LOCAL, data_dir=None):
        self.config = Path(config).expanduser().resolve()
        profile = WorkspaceProfile.load(self.config)
        self.staff = Service("staff", profile.staff_port)
        self.contracts = Service("contracts", profile.contracts_port)
        directory = Path(data_dir or ROOT / "private").expanduser().resolve()
        self.database = directory / "staff" / "staff.sqlite3"
        self.instance = directory / "contracts"
        self.credential = self.instance / "staff-api-token"
        self.lock = Path(str(self.database) + ".running")
        self.children = []
        self.staff_pid = None

    def environment(self):
        """Never inherit another project's database, API credentials or session secrets."""
        env = clean_environment()
        # Browsers scope cookies to hosts, not ports. Distinguish concurrent copies.
        scope = hashlib.sha256(str(self.database).encode("utf-8")).hexdigest()[:12]
        env.update(
            WORKSPACE_CONFIG=str(self.config),
            STAFF_DATABASE=str(self.database),
            CONTRACTS_INSTANCE_PATH=str(self.instance),
            STAFF_API_URL=self.staff.url,
            STAFF_API_TOKEN_FILE=str(self.credential),
            STAFF_WORKSPACE_URL=self.staff.url,
            STAFF_CONTRACT_WORKSPACE_URL=self.contracts.url,
            STAFF_DOCUMENT_HOSTS=os.environ.get("STAFF_DOCUMENT_HOSTS", ""),
            STAFF_SESSION_COOKIE_NAME="staff_" + scope,
            CONTRACTS_SESSION_COOKIE_NAME="contracts_" + scope,
        )
        return env

    def _check_children(self):
        if any(child.poll() is not None for child in self.children):
            raise ValueError("A service stopped. Check its startup message above.")

    def _start(self, service):
        if port_in_use(service.port):
            raise ValueError(f"Port {service.port} is occupied. Choose another port in workspace.json.")
        child = subprocess.Popen(
            [sys.executable, "-X", "utf8", "manage.py", "run", "--host", "127.0.0.1",
             "--port", str(service.port)], cwd=ROOT / (service.name + "-system"), env=self.environment())
        self.children.append(child)
        deadline = time.monotonic() + 30
        while not service.ready():
            self._check_children()
            if time.monotonic() > deadline:
                raise ValueError(f"The {service.name} service did not start within 30 seconds.")
            time.sleep(.2)
        self._check_children()
        if service == self.staff:
            self.staff_pid = int(self.lock.read_text(encoding="ascii").strip())
        print(f"{service.name}: {service.url}", flush=True)

    def _admin_ready(self):
        with closing(sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True)) as conn:
            return conn.execute("SELECT 1 FROM users WHERE active=1 AND role='admin' "
                                "AND must_change_password=0 LIMIT 1").fetchone() is not None

    def run(self):
        # Refuse an already running service, including a healthy one in a different copy.
        for service in (self.staff, self.contracts):
            if port_in_use(service.port):
                raise ValueError(f"Port {service.port} is occupied. Choose another port in workspace.json.")
        recover_staff_lock(self.database)
        try:
            self._start(self.staff)
            if not self._admin_ready():
                print(f"First use: create the staff administrator at {self.staff.url}/setup", flush=True)
                while not self._admin_ready():
                    self._check_children()
                    time.sleep(.5)
            print(provision_token(self.database, self.credential), flush=True)
            self._start(self.contracts)
            print(f"First use: create the contracts administrator at {self.contracts.url}/setup", flush=True)
            print("Keep this window open. Press Ctrl+C to stop both services.", flush=True)
            while True:
                self._check_children()
                time.sleep(.5)
        finally:
            self.stop()

    def stop(self):
        for child in reversed(self.children):
            if child.poll() is None:
                if os.name == "nt":
                    # A Windows venv may forward to a child interpreter.
                    subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        self.children.clear()
        if self.staff_pid is not None and self.lock.is_file():
            try:
                if int(self.lock.read_text(encoding="ascii").strip()) == self.staff_pid:
                    recover_staff_lock(self.database)
            except (ValueError, OSError):
                pass


def clean_environment():
    return {key: value for key, value in os.environ.items()
            if not key.startswith(("STAFF_", "CONTRACTS_", "WORKSPACE_"))}


def run_tests():
    env = clean_environment()
    env.update(WORKSPACE_CONFIG=str(DEFAULTS), PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    failed = False
    for folder in ("staff-system", "contracts-system", "."):
        print(f"Testing {folder}", flush=True)
        result = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"],
                                cwd=ROOT / folder, env=env)
        if result.returncode:
            failed = True
    return int(failed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    new = commands.add_parser("new", help="Create a clean folder or .zip. Omit the path for prompts.")
    new.add_argument("destination", nargs="?")
    new.add_argument("--config", type=Path, help="Explicit base profile instead of the neutral defaults")
    new.add_argument("--name")
    new.add_argument("--accent")
    new.add_argument("--staff-port", type=int)
    new.add_argument("--contracts-port", type=int)
    new.add_argument("--expiry-days", type=int)
    commands.add_parser("test", help="Run all suites with isolated data and the base profile")
    for name in ("validate", "run", "check"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--config", type=Path, default=LOCAL)
        if name == "run":
            cmd.add_argument("--data-dir", type=Path, help="Project-specific private storage directory")
    args = parser.parse_args(argv)
    try:
        if args.command == "new":
            if args.destination is None:
                args.destination = input(r"新项目目录或 ZIP 路径（例如 ..\team-a）> ").strip().strip('"')
                if not args.name:
                    args.name = input("工作区名称（回车使用默认名称）> ").strip() or None
            overrides = {key: value for key, value in vars(args).items()
                         if key not in ("destination", "command", "config") and value is not None}
            target = ProjectTemplate().create(args.destination, config=args.config, **overrides)
            print("已创建", target)
            if target.is_dir():
                print("可在新目录中编辑 workspace.json，然后双击 Start.bat。")
            return 0
        if args.command == "test":
            return run_tests()
        workspace = Workspace(getattr(args, "config", LOCAL), getattr(args, "data_dir", None))
        if args.command == "validate":
            print(f"Valid settings. Staff {workspace.staff.url} / Contracts {workspace.contracts.url}")
        elif args.command == "check":
            for service in (workspace.staff, workspace.contracts):
                print(service.url, service.name, "ready" if service.ready() else "stopped")
        else:
            workspace.run()
        return 0
    except KeyboardInterrupt:
        return 0
    except (ValueError, OSError, sqlite3.Error, EOFError) as error:
        print("Workspace error:", str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


