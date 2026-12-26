from collections import Counter
from flask import Blueprint, current_app, jsonify, request, g
from attachment_store import PdfStore
from datetime import date
from sqlalchemy.exc import IntegrityError

from models import db, Contract
from contract_policy import ContractPolicy
from employee_service import staff_directory, canonical_staff_uuid

contract_bp = Blueprint("contracts", __name__)


def contract_data(contract):
    data = contract.to_dict()
    employee = staff_directory().get(contract.staff_uuid) if contract.staff_uuid else None
    data["staff_uuid"] = contract.staff_uuid
    data["staff_id_snapshot"] = contract.staff_id
    data["staff_id"] = employee["staff_id"] if employee else contract.staff_id
    data["employee_name"] = (
        employee["name"]
        if employee
        else (
            "Unresolved historical employee" if not contract.staff_uuid else "Employee unavailable"
        )
    )
    data["employee_resolved"] = employee is not None
    data["identity_state"] = (
        "resolved"
        if employee
        else ("legacy_unbound" if not contract.staff_uuid else "upstream_missing")
    )
    # Protect restricted contract information
    current_user = getattr(g, "current_user", None)
    if current_user is None or current_user.role == "Viewer":
        data.pop("notes", None)
        data.pop("file_name", None)
        data.pop("file_path", None)
    return data


def validate_contract(data, *, previous_type=None):
    if not isinstance(data, dict):
        raise ValueError("Invalid JSON data.")
    required_fields = ["contract_number", "staff_uuid", "contract_type", "start_date"]
    for field in required_fields:
        value = data.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} is required.")
    contract_number = data["contract_number"].strip().upper()
    staff_uuid = canonical_staff_uuid(data["staff_uuid"].strip())
    contract_type = data["contract_type"].strip()
    if len(contract_number) > 50:
        raise ValueError("Contract number is too long.")
    if not staff_uuid:
        raise ValueError("Select an employee using a canonical staff UUID.")
    policy = ContractPolicy.from_profile(current_app.config["PROFILE"])
    policy.validate_type(contract_type, previous=previous_type)
    employee = staff_directory().get(staff_uuid)
    if employee is None:
        raise ValueError("Employee not found.")
    try:
        start_date = date.fromisoformat(data["start_date"].strip())
        end_date_value = data.get("end_date")
        end_date = date.fromisoformat(end_date_value.strip()) if end_date_value else None
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid date format. Use YYYY-MM-DD.")
    if end_date and end_date < start_date:
        raise ValueError("End date cannot be earlier than start date.")
    notes = data.get("notes") or ""
    if not isinstance(notes, str):
        raise ValueError("Notes must be text.")
    if len(notes) > 5000:
        raise ValueError("Notes are too long.")
    return {
        "contract_number": contract_number,
        "staff_uuid": staff_uuid,
        "staff_id": employee["staff_id"],
        "contract_type": contract_type,
        "start_date": start_date,
        "end_date": end_date,
        "notes": notes.strip(),
    }


@contract_bp.route("/api/contracts", methods=["GET"])
def get_contracts():
    keyword = request.args.get("keyword", "").strip().lower()
    status = request.args.get("status", "").strip().lower()
    if request.args.get("staff_id"):
        return jsonify(error="Use the stable staff_uuid filter."), 400
    staff_uuid = request.args.get("staff_uuid", "")
    if staff_uuid and not canonical_staff_uuid(staff_uuid):
        return jsonify(error="Invalid staff UUID."), 400
    query = Contract.query
    if staff_uuid:
        query = query.filter_by(staff_uuid=staff_uuid)
    contracts = query.order_by(Contract.id.desc()).all()
    if any(contract.staff_uuid for contract in contracts):
        staff_directory().all()  # One complete request-scoped snapshot, not N HTTP calls.
    results = []
    for contract in contracts:
        data = contract_data(contract)
        if status and contract.status.lower() != status:
            continue
        searchable_text = " ".join(
            [
                data["contract_number"],
                data["staff_id"],
                data["employee_name"],
                data["contract_type"],
            ]
        ).lower()
        if keyword and keyword not in searchable_text:
            continue
        results.append(data)
    return jsonify(results)


@contract_bp.route("/api/contracts/<int:contract_id>", methods=["GET"])
def get_contract(contract_id):
    contract = db.session.get(Contract, contract_id)
    if contract is None:
        return jsonify({"error": "Contract not found."}), 404
    return jsonify(contract_data(contract))


@contract_bp.route("/api/contracts", methods=["POST"])
def create_contract():
    try:
        data = validate_contract(request.get_json(silent=True))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    contract = Contract(**data)
    db.session.add(contract)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Duplicate contract number or invalid data."}), 409
    return (
        jsonify({"message": "Contract created successfully.", "contract": contract_data(contract)}),
        201,
    )


@contract_bp.route("/api/contracts/<int:contract_id>", methods=["PUT"])
def update_contract(contract_id):
    contract = db.session.get(Contract, contract_id)
    if contract is None:
        return jsonify({"error": "Contract not found."}), 404
    try:
        data = validate_contract(
            request.get_json(silent=True), previous_type=contract.contract_type
        )
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    for field, value in data.items():
        setattr(contract, field, value)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Duplicate contract number or invalid data."}), 409
    return jsonify(
        {"message": "Contract updated successfully.", "contract": contract_data(contract)}
    )


@contract_bp.route("/api/contracts/<int:contract_id>", methods=["DELETE"])
def delete_contract(contract_id):
    contract = db.session.get(Contract, contract_id)
    if contract is None:
        return jsonify({"error": "Contract not found."}), 404
    if contract.file_path:
        return jsonify({"error": "Remove the attached file before deleting this contract."}), 409
    db.session.delete(contract)
    db.session.commit()
    return jsonify({"message": "Contract deleted successfully."})


@contract_bp.route("/api/contract-stats", methods=["GET"])
def contract_stats():
    contracts = Contract.query.all()
    counts = Counter(contract.status for contract in contracts)
    statistics = {
        "total_contracts": len(contracts),
        "active_contracts": counts["Active"],
        "expiring_soon": counts["Expiring Soon"],
        "expired_contracts": counts["Expired"],
        "pending_contracts": counts["Pending"],
    }
    return jsonify(statistics)


# Contract File Management


@contract_bp.route("/api/contracts/<int:contract_id>/upload", methods=["POST"])
def upload_contract_file(contract_id):
    contract = db.session.get(Contract, contract_id)
    if contract is None:
        return jsonify({"error": "Contract not found."}), 404
    if not canonical_staff_uuid(contract.staff_uuid):
        return jsonify(error="Resolve the historical employee UUID before adding a file."), 409
    if staff_directory().get(contract.staff_uuid) is None:
        return jsonify(error="Employee is unavailable."), 404
    if contract.file_path:
        return jsonify({"error": "A contract file already exists."}), 409
    store = PdfStore.for_collection("contracts")
    upload = request.files.get("file")
    try:
        name = store.validate(upload)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    try:
        with store.store(upload) as stored_name:
            contract.file_name = name
            contract.file_path = stored_name
            db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.error("Contract upload failed.")
        return jsonify(error="Unable to save contract file."), 500
    return (
        jsonify(
            {"message": "Contract file uploaded successfully.", "contract": contract_data(contract)}
        ),
        201,
    )


@contract_bp.route("/api/contracts/<int:contract_id>/download", methods=["GET"])
def download_contract_file(contract_id):
    contract = db.session.get(Contract, contract_id)
    if contract is None:
        return jsonify({"error": "Contract not found."}), 404
    if not contract.file_path:
        return jsonify({"error": "No contract file available."}), 404
    return PdfStore.for_collection("contracts").download(contract.file_path, contract.file_name)


# Remove Contract Attachment


@contract_bp.route("/api/contracts/<int:contract_id>/file", methods=["DELETE"])
def remove_contract_file(contract_id):
    contract = db.session.get(Contract, contract_id)
    if contract is None:
        return jsonify({"error": "Contract not found."}), 404
    if not contract.file_path:
        return jsonify({"error": "No contract file available."}), 404
    try:
        file_path = PdfStore.for_collection("contracts").resolve(contract.file_path)
    except (ValueError, OSError):
        return jsonify(error="Invalid file path."), 400
    # Clear attachment information
    try:
        contract.file_name = None
        contract.file_path = None
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.error("Unable to remove attachment record.")
        return jsonify({"error": "Unable to remove contract attachment."}), 500
    # Remove stored PDF file
    try:
        file_path.unlink(missing_ok=True)
    except OSError:
        current_app.logger.error("Unable to remove stored contract file.")
        return (
            jsonify(
                {
                    "message": "Attachment removed from contract.",
                    "warning": "Stored file requires administrator cleanup.",
                }
            ),
            200,
        )
    return jsonify({"message": "Contract file removed successfully."})
