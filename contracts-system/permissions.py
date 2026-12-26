"""Server-side permissions. The factory registers authentication first."""

from secrets import compare_digest
from flask import g, jsonify, request, session

VALID_ROLES = {"Admin", "HR", "Viewer"}
MANAGEMENT_ROLES = {"Admin", "HR"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def access_denied():
    if request.path.startswith("/api/"):
        return jsonify(error="You do not have permission to perform this action."), 403
    return "Access denied.", 403


def check_role_permissions(user):
    role = user.role
    path = request.path.rstrip("/") or "/"
    if role not in VALID_ROLES:
        return access_denied()
    admin_paths = ("/settings", "/users", "/api/users", "/api/settings")
    if any(path == p or path.startswith(p + "/") for p in admin_paths) and role != "Admin":
        return access_denied()
    if role in MANAGEMENT_ROLES:
        return None
    private_paths = ("/documents", "/api/documents", "/api/document-stats", "/api/document-types")
    if any(path == p or path.startswith(p + "/") for p in private_paths):
        return access_denied()
    if path == "/contracts/add" or (path.startswith("/contracts/") and path.endswith("/edit")):
        return access_denied()
    if path.startswith("/api/contracts/") and path.endswith("/download"):
        return access_denied()
    if path == "/api/auth/logout":
        return None
    if request.method not in SAFE_METHODS:
        return access_denied()
    return None


def check_csrf_token():
    if request.method in SAFE_METHODS:
        return None
    expected = session.get("csrf_token")
    submitted = request.headers.get("X-CSRF-Token", "") or request.form.get("csrf_token", "")
    if (
        not isinstance(expected, str)
        or not expected
        or not isinstance(submitted, str)
        or not submitted
        or not submitted.isascii()
        or not compare_digest(expected, submitted)
    ):
        return jsonify(error="Invalid security token. Refresh the page and try again."), 403
    return None


def enforce_permissions():
    user = getattr(g, "current_user", None)
    if user is not None:
        denied = check_role_permissions(user)
        if denied is not None:
            return denied
    # Includes anonymous login/setup. Other anonymous private requests were
    # already rejected by the preceding authentication hook.
    return check_csrf_token()
