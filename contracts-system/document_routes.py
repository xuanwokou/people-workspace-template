from flask import Blueprint, current_app, jsonify, request
from attachment_store import PdfStore

from models import db, PersonnelDocument

from employee_service import staff_directory, canonical_staff_uuid

document_bp = Blueprint("documents", __name__)


def document_data(document):
    employee = staff_directory().get(document.staff_uuid) if document.staff_uuid else None
    return {
        "id": document.id,
        "staff_uuid": document.staff_uuid,
        "staff_id": employee["staff_id"] if employee else document.staff_id,
        "staff_id_snapshot": document.staff_id,
        "employee_resolved": employee is not None,
        "identity_state": (
            "resolved"
            if employee
            else ("legacy_unbound" if not document.staff_uuid else "upstream_missing")
        ),
        "employee_name": (
            employee["name"]
            if employee
            else (
                "Unresolved historical employee"
                if not document.staff_uuid
                else "Employee unavailable"
            )
        ),
        "filename": document.filename,
        "document_type": document.document_type,
        "notes": document.notes,
        "has_file": bool(document.file_path),
        "uploaded_at": (document.uploaded_at.isoformat() + "Z" if document.uploaded_at else None),
    }


@document_bp.route("/api/document-types", methods=["GET"])
def get_document_types():
    return jsonify(current_app.config["PROFILE"].document_types)


@document_bp.route("/api/documents", methods=["GET"])
def get_documents():
    keyword = request.args.get("keyword", "").strip().lower()
    if request.args.get("staff_id"):
        return jsonify(error="Use the stable staff_uuid filter."), 400
    staff_uuid = request.args.get("staff_uuid", "")
    if staff_uuid and not canonical_staff_uuid(staff_uuid):
        return jsonify(error="Invalid staff UUID."), 400
    document_type = request.args.get("document_type", "").strip()
    query = PersonnelDocument.query
    if staff_uuid:
        query = query.filter_by(staff_uuid=staff_uuid)
    if document_type:
        query = query.filter_by(document_type=document_type)
    documents = query.order_by(PersonnelDocument.id.desc()).all()
    if any(document.staff_uuid for document in documents):
        staff_directory().all()
    results = []
    for document in documents:
        data = document_data(document)
        searchable_text = " ".join(
            [
                data["filename"],
                data["staff_id"],
                data["employee_name"],
                data["document_type"],
                data["notes"] or "",
            ]
        ).lower()
        if keyword and keyword not in searchable_text:
            continue
        results.append(data)
    return jsonify(results)


@document_bp.route("/api/documents/<int:document_id>", methods=["GET"])
def get_document(document_id):
    document = db.session.get(PersonnelDocument, document_id)
    if document is None:
        return jsonify({"error": "Document not found."}), 404
    return jsonify(document_data(document))


@document_bp.route("/api/document-stats", methods=["GET"])
def document_stats():
    documents = PersonnelDocument.query.all()
    employee_ids = set()
    category_counts = {category: 0 for category in current_app.config["PROFILE"].document_types}
    for document in documents:
        if document.staff_uuid:
            employee_ids.add(document.staff_uuid)
        category = document.document_type
        category_counts[category] = category_counts.get(category, 0) + 1
    statistics = {
        "total_documents": len(documents),
        "unresolved_documents": sum(not document.staff_uuid for document in documents),
        "employees_with_documents": len(employee_ids),
        "total_categories": len(current_app.config["PROFILE"].document_types),
        "category_counts": category_counts,
    }
    return jsonify(statistics)


# Personnel Document File Management


@document_bp.route("/api/documents", methods=["POST"])
def upload_document():
    staff_uuid = canonical_staff_uuid(request.form.get("staff_uuid", "").strip())
    document_type = request.form.get("document_type", "").strip()
    notes = request.form.get("notes", "").strip()
    # Validate employee
    if not staff_uuid:
        return jsonify({"error": "A canonical staff UUID is required."}), 400
    employee = staff_directory().get(staff_uuid)
    if employee is None:
        return jsonify({"error": "Employee not found."}), 404
    # Validate document category
    if document_type not in current_app.config["PROFILE"].document_types:
        return jsonify({"error": "Invalid document category."}), 400
    # Validate notes
    if len(notes) > 5000:
        return jsonify({"error": "Notes are too long."}), 400
    store = PdfStore.for_collection("documents")
    upload = request.files.get("file")
    try:
        name = store.validate(upload)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    try:
        with store.store(upload) as stored_name:
            document = PersonnelDocument(
                staff_uuid=staff_uuid,
                staff_id=employee["staff_id"],
                filename=name,
                document_type=document_type,
                file_path=stored_name,
                notes=notes,
            )
            db.session.add(document)
            db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.error("Personnel document upload failed.")
        return jsonify(error="Unable to upload document."), 500
    return (
        jsonify(
            {
                "message": "Personnel document uploaded successfully.",
                "document": document_data(document),
            }
        ),
        201,
    )


@document_bp.route("/api/documents/<int:document_id>/download", methods=["GET"])
def download_document(document_id):
    document = db.session.get(PersonnelDocument, document_id)
    if document is None:
        return jsonify({"error": "Document not found."}), 404
    if not document.file_path:
        return jsonify({"error": "Document file not available."}), 404
    return PdfStore.for_collection("documents").download(document.file_path, document.filename)


@document_bp.route("/api/documents/<int:document_id>", methods=["DELETE"])
def delete_document(document_id):
    document = db.session.get(PersonnelDocument, document_id)
    if document is None:
        return jsonify({"error": "Document not found."}), 404
    file_path = None
    if document.file_path:
        try:
            file_path = PdfStore.for_collection("documents").resolve(document.file_path)
        except (ValueError, OSError):
            return jsonify(error="Invalid file path."), 400
    # Remove database record
    try:
        db.session.delete(document)
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.error("Document database deletion failed.")
        return jsonify({"error": "Unable to delete document."}), 500
    # Remove stored PDF
    if file_path is not None:
        try:
            file_path.unlink(missing_ok=True)
        except OSError:
            current_app.logger.error("Stored document deletion failed.")
            return (
                jsonify(
                    {
                        "message": "Document record deleted.",
                        "warning": "Stored file requires administrator cleanup.",
                    }
                ),
                200,
            )
    return jsonify({"message": "Document deleted successfully."})
