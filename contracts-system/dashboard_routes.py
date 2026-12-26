from flask import Blueprint, jsonify, g

from collections import Counter

from models import Contract, PersonnelDocument, User

from employee_service import staff_directory

dashboard_bp = Blueprint("dashboard", __name__)

# Dashboard Statistics API


@dashboard_bp.route("/api/dashboard", methods=["GET"])
def get_dashboard():
    current_user = getattr(g, "current_user", None)
    if current_user is None:
        return jsonify({"error": "Authentication required."}), 401
    can_manage = current_user.role in ["Admin", "HR"]
    is_admin = current_user.role == "Admin"
    # Employee statistics
    employees = staff_directory().all()
    total_employees = len(employees)
    active_employees = sum(employee.get("status_code") == "active" for employee in employees)
    non_active_employees = total_employees - active_employees
    department_counts = Counter(employee.get("department") or "Other" for employee in employees)
    # Contract statistics
    contracts = Contract.query.all()
    contract_counts = {"Active": 0, "Expiring Soon": 0, "Expired": 0, "Pending": 0}
    expiry_alerts = []
    expired_contracts = []
    for contract in contracts:
        status = contract.status
        contract_counts[status] = contract_counts.get(status, 0) + 1
        employee = staff_directory().get(contract.staff_uuid) if contract.staff_uuid else None
        # Contract alert information
        alert = {
            "id": contract.id,
            "contract_number": contract.contract_number,
            "staff_uuid": contract.staff_uuid,
            "staff_id": employee["staff_id"] if employee else contract.staff_id,
            "staff_id_snapshot": contract.staff_id,
            "employee_resolved": employee is not None,
            "identity_state": (
                "resolved"
                if employee
                else ("legacy_unbound" if not contract.staff_uuid else "upstream_missing")
            ),
            "employee_name": (
                employee.get("name", "Unknown") if employee else "Unresolved employee reference"
            ),
            "contract_type": contract.contract_type,
            "end_date": (contract.end_date.isoformat() if contract.end_date else None),
            "days_remaining": contract.days_remaining,
            "status": status,
        }
        if status == "Expiring Soon":
            expiry_alerts.append(alert)
        elif status == "Expired":
            expired_contracts.append(alert)
    # Sort contracts by expiry date
    expiry_alerts.sort(key=lambda item: item["days_remaining"])
    expired_contracts.sort(key=lambda item: item["days_remaining"], reverse=True)
    # Dashboard response
    dashboard_data = {
        "employees": {
            "total": total_employees,
            "active": active_employees,
            "non_active": non_active_employees,
            "by_department": dict(department_counts),
        },
        "contracts": {
            "total": len(contracts),
            "active": contract_counts["Active"],
            "expiring_soon": contract_counts["Expiring Soon"],
            "expired": contract_counts["Expired"],
            "pending": contract_counts["Pending"],
            "by_status": contract_counts,
        },
        "expiry_alerts": expiry_alerts,
        "expired_contracts": expired_contracts,
        "documents": None,
        "users": None,
        "permissions": {"can_manage_records": can_manage, "is_admin": is_admin},
    }
    # Restricted personnel document data
    if can_manage:
        documents = PersonnelDocument.query.all()
        document_categories = Counter(document.document_type for document in documents)
        employee_ids = {document.staff_uuid for document in documents if document.staff_uuid}
        dashboard_data["documents"] = {
            "total": len(documents),
            "unresolved_documents": sum(not document.staff_uuid for document in documents),
            "employees_with_documents": len(employee_ids),
            "by_category": dict(document_categories),
        }
    # Administrator-only user statistics
    if is_admin:
        users = User.query.all()
        dashboard_data["users"] = {
            "total": len(users),
            "active": sum(user.is_active for user in users),
            "inactive": sum(not user.is_active for user in users),
        }
    return jsonify(dashboard_data)
