"""Local personnel application factory. Imports do not create files or a DB."""

import hashlib
import io
import ipaddress
import os
from pathlib import Path
import secrets
import sys
import time
from datetime import timedelta
from urllib.parse import urlsplit

from flask import Flask, Request, abort, g, jsonify, redirect, render_template, request, url_for
from werkzeug.security import generate_password_hash
from models import User, db

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
from template_core import WorkspaceProfile

MAX_REQUEST_BYTES = 12 * 1024 * 1024


class MemoryUploadRequest(Request):
    def _get_file_stream(
        self, total_content_length, content_type, filename=None, content_length=None
    ):
        return io.BytesIO()


def configuration(overrides=None):
    """Resolve configuration without creating an application, files or database."""
    supplied = dict(overrides or {})
    profile = supplied.get("PROFILE") or WorkspaceProfile.load()
    staff_url = f"http://127.0.0.1:{profile.staff_port}"
    instance = (
        Path(
            supplied.get("INSTANCE_PATH")
            or os.environ.get("CONTRACTS_INSTANCE_PATH")
            or ROOT / "instance"
        )
        .expanduser()
        .resolve()
    )
    values = dict(
        INSTANCE_PATH=str(instance),
        SQLALCHEMY_DATABASE_URI=os.environ.get("CONTRACTS_DATABASE_URI")
        or "sqlite:///" + (instance / "contracts.db").as_posix(),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={"hide_parameters": True},
        SECRET_KEY=os.environ.get("CONTRACTS_SECRET_KEY"),
        SECRET_KEY_FILE=os.environ.get("CONTRACTS_SECRET_KEY_FILE")
        or str(instance / "secret_key.txt"),
        SESSION_COOKIE_NAME=os.environ.get("CONTRACTS_SESSION_COOKIE_NAME", "contracts_session"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("CONTRACTS_COOKIE_SECURE", "0") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        SESSION_REFRESH_EACH_REQUEST=False,
        MAX_CONTENT_LENGTH=MAX_REQUEST_BYTES,
        MAX_FORM_MEMORY_SIZE=512 * 1024,
        MAX_FORM_PARTS=20,
        STAFF_API_URL=os.environ.get("STAFF_API_URL", staff_url),
        STAFF_API_TOKEN=os.environ.get("STAFF_API_TOKEN"),
        STAFF_API_TOKEN_FILE=os.environ.get("STAFF_API_TOKEN_FILE")
        or str(instance / "staff-api-token"),
        STAFF_WORKSPACE_URL=os.environ.get("STAFF_WORKSPACE_URL", staff_url),
    )
    values.update(supplied)
    values["PROFILE"] = profile
    values["INSTANCE_PATH"] = str(instance)
    return values


def _persistent_secret(filename):
    path = Path(filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        fd = None
    except OSError:
        raise RuntimeError("Unable to create the private session key file.") from None
    if fd is not None:
        try:
            with os.fdopen(fd, "w", encoding="ascii") as handle:
                handle.write(secrets.token_hex(32))
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            raise RuntimeError("Unable to save the private session key.") from None
    for _ in range(10):
        try:
            key = path.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            raise RuntimeError("Unable to read the private session key.") from None
        if len(key) >= 32:
            return key
        time.sleep(0.01)
    raise RuntimeError("The private session key is invalid. Restore it securely before starting.")


def _local_setup_request():
    try:
        address = ipaddress.ip_address(request.remote_addr or "")
        host = urlsplit(request.host_url).hostname
        return address.is_loopback and host in {"localhost", "127.0.0.1", "::1"}
    except ValueError:
        return False


def create_app(config=None):
    values = configuration(config)
    app = Flask(__name__, instance_path=values["INSTANCE_PATH"])
    app.config.update(values)
    app.jinja_env.globals["profile"] = app.config["PROFILE"]
    app.request_class = MemoryUploadRequest
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    if not app.config["SECRET_KEY"]:
        app.config["SECRET_KEY"] = _persistent_secret(app.config["SECRET_KEY_FILE"])
    if not app.testing and len(app.config["SECRET_KEY"]) < 32:
        raise RuntimeError("Configure a private signing key of at least 32 characters.")
    identity = str(app.config["SQLALCHEMY_DATABASE_URI"]) + "\0" + app.instance_path
    app.config["SESSION_DATABASE_ID"] = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    app.config["DUMMY_PASSWORD_HASH"] = generate_password_hash(secrets.token_urlsafe(32))
    db.init_app(app)
    from migration import migrate_database

    with app.app_context():
        migrate_database(app)

    from auth_routes import (
        auth_bp,
        create_initial_admin,
        csrf_token,
        get_current_user,
        initial_admin_values,
        SetupUnavailable,
    )
    from permissions import enforce_permissions
    from employee_service import StaffServiceError, staff_directory
    from contract_routes import contract_bp
    from document_routes import document_bp
    from user_routes import user_bp
    from dashboard_routes import dashboard_bp

    for blueprint in (auth_bp, contract_bp, document_bp, user_bp, dashboard_bp):
        app.register_blueprint(blueprint)
    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def require_authentication():
        g.current_user = None
        if request.endpoint == "static":
            return None
        if request.endpoint == "setup":
            if User.query.first() is not None:
                abort(404)
            if not _local_setup_request():
                abort(403)
        g.current_user = get_current_user()
        public = {"health", "setup", "login_page", "auth.login", "auth.current_user", "auth.csrf"}
        if request.endpoint in public:
            return None
        if g.current_user is None:
            if request.path.startswith("/api/"):
                return jsonify(error="Authentication required.", authenticated=False), 401
            return redirect(url_for("login_page"))
        return None

    # This order is deliberate: role/CSRF enforcement sees an authenticated user.
    app.before_request(enforce_permissions)

    @app.after_request
    def protect_responses(response):
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.get("/health")
    def health():
        return jsonify(status="ok", service="contracts")

    @app.route("/setup", methods=["GET", "POST"])
    def setup():
        errors, form = {}, request.form.to_dict() if request.method == "POST" else {}
        if request.method == "POST":
            values, errors = initial_admin_values(form)
            if not errors:
                try:
                    create_initial_admin(values)
                except SetupUnavailable:
                    abort(404)
                except Exception:
                    db.session.rollback()
                    app.logger.error("Initial administrator setup failed.")
                    errors["form"] = (
                        "Unable to complete setup. Retry locally or contact the operator."
                    )
                else:
                    return redirect(url_for("login_page"))
        # Passwords are never reflected into HTML or logs.
        public_form = {key: form.get(key, "") for key in ("username", "full_name", "email")}
        return render_template("setup.html", errors=errors, form=public_form), (
            400 if errors else 200
        )

    @app.get("/login")
    def login_page():
        if User.query.first() is None:
            return redirect(url_for("setup"))
        return render_template("login.html")

    @app.get("/")
    def home():
        return render_template("index.html")

    @app.get("/api/employees")
    def employee_list():
        return jsonify(
            staff_directory().search(
                keyword=request.args.get("keyword", ""),
                department=request.args.get("department", ""),
                status=request.args.get("status", ""),
            )
        )

    @app.get("/api/employees/<staff_uuid>")
    def employee_details(staff_uuid):
        employee = staff_directory().get(staff_uuid)
        return (
            (jsonify(employee), 200)
            if employee is not None
            else (jsonify(error="Employee not found."), 404)
        )

    @app.get("/api/employee-stats")
    def employee_stats():
        return jsonify(staff_directory().statistics())

    @app.get("/employees")
    def employees_page():
        return render_template("employees.html")

    @app.get("/employees/<staff_uuid>")
    def employee_details_page(staff_uuid):
        import uuid

        try:
            if str(uuid.UUID(staff_uuid)) != staff_uuid:
                abort(404)
        except (ValueError, TypeError):
            abort(404)
        return render_template("employee_details.html", staff_uuid=staff_uuid, staff_id=staff_uuid)

    @app.get("/contracts")
    def contracts_page():
        return render_template("contracts.html")

    @app.get("/contracts/add")
    def add_contract_page():
        return render_template("add_contract.html")

    @app.get("/contracts/<int:contract_id>")
    def contract_details_page(contract_id):
        return render_template("contract_details.html", contract_id=contract_id)

    @app.get("/contracts/<int:contract_id>/edit")
    def edit_contract_page(contract_id):
        return render_template("add_contract.html", contract_id=contract_id)

    @app.get("/documents")
    def documents_page():
        return render_template("documents.html")

    @app.get("/documents/upload")
    def upload_document_page():
        return render_template("upload_document.html")

    @app.get("/settings")
    def settings_page():
        return render_template("settings.html")

    @app.errorhandler(StaffServiceError)
    def staff_service_unavailable(error):
        # No upstream URL, token, raw response or exception chain is exposed.
        return (
            jsonify(
                error="The staff service is temporarily unavailable. Contact the local operator.",
                code="STAFF_SERVICE_UNAVAILABLE",
            ),
            503,
        )

    @app.errorhandler(413)
    def too_large(error):
        return jsonify(error="The request is too large. PDF files must be at most 10 MiB."), 413

    @app.errorhandler(500)
    def internal_error(error):
        db.session.rollback()
        if request.path.startswith("/api/"):
            return jsonify(error="An internal system error occurred."), 500
        return "An internal system error occurred. Contact the local operator.", 500

    return app


if __name__ == "__main__":
    from manage import main

    raise SystemExit(main(["run"]))
