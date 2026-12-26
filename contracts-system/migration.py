"""Add stable remote UUIDs without guessing identities or rewriting old rows."""

from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from models import db

SCHEMA_VERSION = 2
IDENTITY_TABLES = ("contracts", "personnel_documents")


def _backup(path):
    folder = path.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = folder / f"contracts-before-v2-{stamp}-{uuid4().hex}.sqlite3"
    descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    source = target = None
    try:
        source = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15)
        target = sqlite3.connect(destination)
        source.backup(target)
        if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("Pre-upgrade database backup failed its integrity check.")
    except Exception:
        if target is not None:
            target.close()
            target = None
        destination.unlink(missing_ok=True)
        raise
    finally:
        if target is not None:
            target.close()
        if source is not None:
            source.close()
    return destination


def migrate_database(app):
    """Call inside app.app_context(), after db.init_app and before create_all.

    Versions 0/1 are the supplied legacy schema. Existing snapshots retain their
    visible staff codes; only new, explicitly UUID-resolved writes are bound.
    SQLite does not enforce the old VARCHAR(20) declaration, so its legacy
    columns need no destructive rebuild for the new 50-character route limit.
    """
    engine = db.engine
    if engine.dialect.name != "sqlite":
        raise RuntimeError("This local migration supports SQLite only.")
    database = engine.url.database
    path = Path(database).resolve() if database and database != ":memory:" else None
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
    with engine.connect() as connection:
        version = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
        tables = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if version > SCHEMA_VERSION:
            raise RuntimeError("This database requires a newer contracts application.")
        if version == SCHEMA_VERSION:
            for table in IDENTITY_TABLES:
                columns = {
                    row[1] for row in connection.exec_driver_sql(f"PRAGMA table_info({table})")
                }
                if "staff_uuid" not in columns:
                    raise RuntimeError(
                        "The database schema is incomplete; restore or review it before continuing."
                    )
            return {"version": SCHEMA_VERSION, "backup": None, "upgraded": False}
        if tables and not tables.intersection({"employee", "users", *IDENTITY_TABLES}):
            raise RuntimeError("The selected file is not a recognized personnel database.")
    backup = _backup(path) if path and tables else None
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        if connection.exec_driver_sql("PRAGMA user_version").scalar_one() > SCHEMA_VERSION:
            raise RuntimeError("This database requires a newer contracts application.")
        for table in IDENTITY_TABLES:
            columns = {row[1] for row in connection.exec_driver_sql(f"PRAGMA table_info({table})")}
            if columns and "staff_uuid" not in columns:
                connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN staff_uuid VARCHAR(36)")
        db.metadata.create_all(bind=connection)
        for table in IDENTITY_TABLES:
            connection.exec_driver_sql(
                f"CREATE INDEX IF NOT EXISTS ix_{table}_staff_uuid ON {table}(staff_uuid)"
            )
        connection.exec_driver_sql(f"PRAGMA user_version={SCHEMA_VERSION}")
    return {
        "version": SCHEMA_VERSION,
        "backup": str(backup) if backup else None,
        "upgraded": bool(tables),
    }
