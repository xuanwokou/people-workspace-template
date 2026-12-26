"""Persistent records for the contracts workspace."""

from flask import current_app
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash
from contract_policy import ContractPolicy
from datetime import date, datetime, timezone

db = SQLAlchemy()


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Contract(db.Model):
    __tablename__ = "contracts"
    id = db.Column(db.Integer, primary_key=True)
    contract_number = db.Column(db.String(50), unique=True, nullable=False)
    staff_id = db.Column(db.String(50), nullable=False, index=True)
    # NULL is retained only for explicitly unresolved pre-integration history.
    staff_uuid = db.Column(db.String(36), nullable=True, index=True)
    contract_type = db.Column(db.String(100), nullable=False)
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=True)
    file_name = db.Column(db.String(255))
    file_path = db.Column(db.String(500))
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    updated_at = db.Column(db.DateTime, default=utc_now, onupdate=utc_now, nullable=False)
    __table_args__ = (
        db.CheckConstraint(
            "end_date IS NULL OR end_date >= start_date", name="valid_contract_dates"
        ),
    )

    # Calculate contract status automatically
    @property
    def status(self):
        policy = ContractPolicy.from_profile(current_app.config["PROFILE"])
        return policy.status_on(self.start_date, self.end_date, date.today())

    # Calculate remaining contract days
    @property
    def days_remaining(self):
        if self.end_date is None:
            return None
        return (self.end_date - date.today()).days

    # Convert contract record to JSON-compatible data
    def to_dict(self):
        return {
            "id": self.id,
            "contract_number": self.contract_number,
            "staff_id": self.staff_id,
            "staff_id_snapshot": self.staff_id,
            "staff_uuid": self.staff_uuid,
            "contract_type": self.contract_type,
            "start_date": self.start_date.isoformat(),
            "end_date": (self.end_date.isoformat() if self.end_date else None),
            "status": self.status,
            "days_remaining": self.days_remaining,
            "file_name": self.file_name,
            "notes": self.notes,
            "created_at": (self.created_at.isoformat() + "Z" if self.created_at else None),
            "updated_at": (self.updated_at.isoformat() + "Z" if self.updated_at else None),
        }


class PersonnelDocument(db.Model):
    __tablename__ = "personnel_documents"
    id = db.Column(db.Integer, primary_key=True)
    staff_id = db.Column(db.String(50), nullable=False, index=True)
    staff_uuid = db.Column(db.String(36), nullable=True, index=True)
    filename = db.Column(db.String(255), nullable=False)
    document_type = db.Column(db.String(100), nullable=False)
    file_path = db.Column(db.String(500))
    notes = db.Column(db.Text)
    uploaded_at = db.Column(db.DateTime, default=utc_now, nullable=False)


# User Account Model


class User(db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False, index=True)
    full_name = db.Column(db.String(150), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="Viewer")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)
    last_login = db.Column(db.DateTime, nullable=True)
    __table_args__ = (
        db.CheckConstraint("role IN ('Admin', 'HR', 'Viewer')", name="valid_user_role"),
    )

    # Securely store password
    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    # Verify password
    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    # Check administrator permissions
    @property
    def is_admin(self):
        return self.is_active and self.role == "Admin"

    # Check document management permissions
    @property
    def can_manage_records(self):
        return self.is_active and self.role in ["Admin", "HR"]

    # Convert user information to JSON
    def to_dict(self):
        return {
            "id": self.id,
            "username": self.username,
            "full_name": self.full_name,
            "email": self.email,
            "role": self.role,
            "is_active": self.is_active,
            "created_at": (self.created_at.isoformat() + "Z" if self.created_at else None),
            "updated_at": (self.updated_at.isoformat() + "Z" if self.updated_at else None),
            "last_login": (self.last_login.isoformat() + "Z" if self.last_login else None),
        }
