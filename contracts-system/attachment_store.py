"""Private PDF storage shared by contract and personnel document routes."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from flask import abort, current_app, send_file
from werkzeug.datastructures import FileStorage


@dataclass(frozen=True)
class PdfStore:
    """User-visible names are metadata. Only random identifiers are used on disk."""

    folder: Path
    max_bytes: int = 10 * 1024 * 1024

    @classmethod
    def for_collection(cls, name: str):
        if name not in ("documents", "contracts"):
            raise ValueError("Invalid attachment collection.")
        return cls(Path(current_app.instance_path) / "uploads" / name)

    def validate(self, upload: FileStorage | None) -> str:
        if upload is None or not upload.filename:
            raise ValueError("Please select a file.")
        name = upload.filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
        if not name.isprintable() or len(name) > 255 or not name[:-4].strip():
            raise ValueError("Use a valid PDF name of up to 255 characters.")
        if not name.lower().endswith(".pdf"):
            raise ValueError("Only PDF files are allowed.")
        stream = upload.stream
        stream.seek(0, 2)
        size = stream.tell()
        stream.seek(0)
        if size > self.max_bytes:
            raise ValueError("File size cannot exceed 10 MiB.")
        signature = stream.read(5)
        stream.seek(0)
        if signature != b"%PDF-":
            raise ValueError("Invalid PDF file.")
        return name

    @contextmanager
    def store(self, upload: FileStorage):
        """Remove a newly created file if writing or the database commit fails."""
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = self.folder / f"{uuid4().hex}.pdf"
        handle = target.open("xb")
        try:
            with handle:
                upload.save(handle)
            yield target.name
        except Exception:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                current_app.logger.error("Unable to clean up an uncommitted attachment.")
            raise

    def resolve(self, stored_name: str) -> Path:
        if not stored_name or "/" in stored_name or "\\" in stored_name or ":" in stored_name:
            raise ValueError("Invalid file path.")
        target = self.folder / stored_name
        if target.is_symlink() or target.resolve().parent != self.folder.resolve():
            raise ValueError("Invalid file path.")
        return target

    def download(self, stored_name: str, display_name: str):
        try:
            target = self.resolve(stored_name)
        except (ValueError, OSError):
            abort(404)
        if not target.is_file():
            abort(404)
        return send_file(
            target, as_attachment=True, download_name=display_name, mimetype="application/pdf"
        )
