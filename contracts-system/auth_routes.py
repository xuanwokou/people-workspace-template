"""Session authentication without application or database creation at import."""

import hashlib
import hmac
import time
from collections import deque
from secrets import token_urlsafe
from threading import Lock

from flask import Blueprint, current_app, g, jsonify, request, session
from sqlalchemy import text
from werkzeug.security import check_password_hash
from models import User, db, utc_now

auth_bp = Blueprint("auth", __name__)


def csrf_token():
    if not isinstance(session.get("csrf_token"), str) or not session["csrf_token"]:
        session["csrf_token"] = token_urlsafe(32)
    return session["csrf_token"]


def get_session_fingerprint(user):
    fields = (
        current_app.config["SESSION_DATABASE_ID"],
        str(user.id),
        user.username,
        user.password_hash,
        user.role,
        str(user.is_active),
        user.updated_at.isoformat() if user.updated_at else "",
    )
    key = current_app.secret_key
    if isinstance(key, str):
        key = key.encode("utf-8")
    return hmac.new(key, "\0".join(fields).encode("utf-8"), hashlib.sha256).hexdigest()


def get_current_user():
    if session.get("database_id") != current_app.config["SESSION_DATABASE_ID"]:
        if session.get("user_id") is not None:
            session.clear()
        return None
    user_id = session.get("user_id")
    if not isinstance(user_id, int):
        return None
    user = db.session.get(User, user_id)
    if user is None or not user.is_active:
        session.clear()
        return None
    saved = session.get("security_fingerprint")
    if not isinstance(saved, str) or not hmac.compare_digest(saved, get_session_fingerprint(user)):
        session.clear()
        return None
    return user


def authenticate_user(user):
    session.clear()
    session.update(
        user_id=user.id,
        database_id=current_app.config["SESSION_DATABASE_ID"],
        security_fingerprint=get_session_fingerprint(user),
        csrf_token=token_urlsafe(32),
    )
    session.permanent = True


def _limited(username):
    state = current_app.extensions.setdefault(
        "contracts_login_limits", {"lock": Lock(), "attempts": {}}
    )
    stamp = time.monotonic()
    ip = request.remote_addr or "unknown"
    keys = (
        hashlib.sha256(("ip\0" + ip).encode()).hexdigest(),
        hashlib.sha256(("user\0" + ip + "\0" + username).encode()).hexdigest(),
    )
    with state["lock"]:
        attempts = state["attempts"]
        for key in list(attempts):
            queue = attempts[key]
            while queue and stamp - queue[0] >= 60:
                queue.popleft()
            if not queue:
                del attempts[key]
        if len(attempts.get(keys[0], ())) >= 30 or len(attempts.get(keys[1], ())) >= 10:
            return True
        for key in keys:
            attempts.setdefault(key, deque()).append(stamp)
    return False


def initial_admin_values(form):
    username = str(form.get("username", "")).strip().lower()
    name = str(form.get("full_name", "")).strip()
    email = str(form.get("email", "")).strip().lower()
    password = form.get("password", "")
    errors = {}
    if (
        not 1 <= len(username) <= 80
        or not username.isascii()
        or not all(c.isalnum() or c in "._-" for c in username)
    ):
        errors["username"] = "Use up to 80 letters, numbers, dots, underscores or hyphens."
    if not 1 <= len(name) <= 150 or not name.isprintable():
        errors["full_name"] = "Enter a display name of up to 150 printable characters."
    if (
        not 3 <= len(email) <= 150
        or email.count("@") != 1
        or not all(email.split("@"))
        or any(c.isspace() for c in email)
    ):
        errors["email"] = "Enter a valid account email address."
    if not isinstance(password, str) or not 12 <= len(password) <= 128 or not password.strip():
        errors["password"] = "Use a password of 12 to 128 characters."
    if password != form.get("password_confirm"):
        errors["password_confirm"] = "Passwords must match."
    return dict(username=username, full_name=name, email=email, password=password), errors


class SetupUnavailable(ValueError):
    pass


def create_initial_admin(values):
    """Serialize first-account creation on the local SQLite database."""
    db.session.rollback()
    try:
        db.session.execute(text("BEGIN IMMEDIATE"))
        if User.query.first() is not None:
            raise SetupUnavailable("Initial account setup is already complete.")
        user = User(
            username=values["username"],
            full_name=values["full_name"],
            email=values["email"],
            role="Admin",
            is_active=True,
        )
        user.set_password(values["password"])
        db.session.add(user)
        db.session.commit()
        return user
    except Exception:
        db.session.rollback()
        raise


@auth_bp.get("/api/auth/csrf")
def csrf():
    return jsonify(csrf_token=csrf_token())


@auth_bp.post("/api/auth/login")
def login():
    if not request.is_json:
        return jsonify(error="JSON request required."), 415
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Invalid login request."), 400
    username, password = data.get("username", ""), data.get("password", "")
    if not isinstance(username, str) or not isinstance(password, str):
        return jsonify(error="Invalid login information."), 400
    username = username.strip().lower()
    if not username or not password or len(username) > 80 or len(password) > 1024:
        return jsonify(error="Invalid login information."), 400
    if _limited(username):
        return (
            jsonify(error="Too many login attempts. Try again later."),
            429,
            {"Retry-After": "60"},
        )
    user = User.query.filter_by(username=username).first()
    password_hash = (
        user.password_hash if user is not None else current_app.config["DUMMY_PASSWORD_HASH"]
    )
    valid = check_password_hash(password_hash, password)
    if user is None or not user.is_active or not valid:
        return jsonify(error="Invalid username or password."), 401
    try:
        user.last_login = utc_now()
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.error("Unable to complete account sign-in.")
        return jsonify(error="Unable to complete login."), 500
    authenticate_user(user)
    return jsonify(
        message="Login successful.", user=user.to_dict(), csrf_token=session["csrf_token"]
    )


@auth_bp.post("/api/auth/logout")
def logout():
    session.clear()
    return jsonify(message="Logout successful.")


@auth_bp.get("/api/auth/me")
def current_user():
    user = getattr(g, "current_user", None) or get_current_user()
    if user is None:
        return jsonify(authenticated=False, error="Authentication required."), 401
    return jsonify(authenticated=True, user=user.to_dict(), csrf_token=csrf_token())
