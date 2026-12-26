from functools import wraps
from flask import Blueprint, jsonify, request, g
from sqlalchemy.exc import IntegrityError

from models import db, User
from permissions import VALID_ROLES

user_bp = Blueprint("users", __name__)


def admin_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        current_user = getattr(g, "current_user", None)
        if current_user is None:
            return jsonify({"error": "Authentication required."}), 401
        if not current_user.is_admin:
            return jsonify({"error": "Administrator access required."}), 403
        return function(*args, **kwargs)

    return wrapper


def validate_user_data(data):
    if not isinstance(data, dict):
        raise ValueError("Invalid user data.")
    fields = ["username", "full_name", "email", "role"]
    for field in fields:
        if not isinstance(data.get(field), str):
            raise ValueError(f"{field} is required.")
    username = data["username"].strip().lower()
    full_name = data["full_name"].strip()
    email = data["email"].strip().lower()
    role = data["role"].strip()
    if not username or len(username) > 80:
        raise ValueError("Invalid username.")
    if not all(char.isascii() and (char.isalnum() or char in "._-") for char in username):
        raise ValueError("Username contains invalid characters.")
    if not full_name or len(full_name) > 150:
        raise ValueError("Invalid full name.")
    if (
        not email
        or len(email) > 150
        or email.count("@") != 1
        or not all(email.split("@"))
        or any(char.isspace() for char in email)
    ):
        raise ValueError("Invalid email address.")
    if role not in VALID_ROLES:
        raise ValueError("Invalid user role.")
    return {"username": username, "full_name": full_name, "email": email, "role": role}


def validate_password(password):
    if not isinstance(password, str):
        raise ValueError("Password is required.")
    if len(password) < 12:
        raise ValueError("Password must contain at least 12 characters.")
    if len(password) > 1024:
        raise ValueError("Password is too long.")


@user_bp.route("/api/users", methods=["GET"])
@admin_required
def get_users():
    users = User.query.order_by(User.id.asc()).all()
    return jsonify([user.to_dict() for user in users])


@user_bp.route("/api/users/stats", methods=["GET"])
@admin_required
def get_user_stats():
    users = User.query.all()
    return jsonify(
        {
            "total_users": len(users),
            "active_users": sum(user.is_active for user in users),
            "inactive_users": sum(not user.is_active for user in users),
            "total_roles": len(VALID_ROLES),
            "admin_count": sum(user.role == "Admin" for user in users),
            "hr_count": sum(user.role == "HR" for user in users),
            "viewer_count": sum(user.role == "Viewer" for user in users),
        }
    )


@user_bp.route("/api/users/<int:user_id>", methods=["GET"])
@admin_required
def get_user(user_id):
    user = db.session.get(User, user_id)
    if user is None:
        return jsonify({"error": "User not found."}), 404
    return jsonify(user.to_dict())


@user_bp.route("/api/users", methods=["POST"])
@admin_required
def create_user():
    data = request.get_json(silent=True)
    try:
        values = validate_user_data(data)
        password = data.get("password")
        validate_password(password)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    user = User(**values, is_active=True)
    user.set_password(password)
    try:
        db.session.add(user)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Username or email already exists."}), 409
    return jsonify({"message": "User created successfully.", "user": user.to_dict()}), 201


@user_bp.route("/api/users/<int:user_id>", methods=["PUT"])
@admin_required
def update_user(user_id):
    user = db.session.get(User, user_id)
    if user is None:
        return jsonify({"error": "User not found."}), 404
    data = request.get_json(silent=True)
    try:
        values = validate_user_data(data)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    # Prevent administrator self-demotion
    if user.id == g.current_user.id and values["role"] != "Admin":
        return jsonify({"error": "You cannot change your own administrator role."}), 403
    for field, value in values.items():
        setattr(user, field, value)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Username or email already exists."}), 409
    return jsonify({"message": "User updated successfully.", "user": user.to_dict()})


@user_bp.route("/api/users/<int:user_id>/status", methods=["PATCH"])
@admin_required
def update_user_status(user_id):
    user = db.session.get(User, user_id)
    if user is None:
        return jsonify({"error": "User not found."}), 404
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("is_active"), bool):
        return jsonify({"error": "Invalid account status."}), 400
    if user.id == g.current_user.id and not data["is_active"]:
        return jsonify({"error": "You cannot deactivate your own account."}), 403
    user.is_active = data["is_active"]
    db.session.commit()
    return jsonify({"message": "Account status updated successfully.", "user": user.to_dict()})


@user_bp.route("/api/users/<int:user_id>/reset-password", methods=["POST"])
@admin_required
def reset_user_password(user_id):
    user = db.session.get(User, user_id)
    if user is None:
        return jsonify({"error": "User not found."}), 404
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid request."}), 400
    password = data.get("password")
    try:
        validate_password(password)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    user.set_password(password)
    db.session.commit()
    return jsonify({"message": "Password reset successfully."})
