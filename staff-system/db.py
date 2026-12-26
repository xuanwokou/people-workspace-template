"""SQLite persistence. No production records are bundled with this project."""
import sqlite3
import re
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from flask import current_app, g

GROUPS = ('departments', 'positions', 'locations', 'employment_types', 'statuses')
FIXED_REFERENCES = {
 'employment_types': [('full_time','Full-time'),('part_time','Part-time'),('intern','Internship')],
 'statuses': [('probation','Probation'),('active','Active'),('leave','On leave'),('ended','Employment ended')],
}

def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')

def normalized(value):
    return unicodedata.normalize('NFKC', value).strip().casefold()

def get_db():
    if 'db' not in g:
        g.db = sqlite3.connect(current_app.config['DATABASE'], timeout=15)
        g.db.row_factory = sqlite3.Row
        g.db.execute('PRAGMA foreign_keys=ON')
        g.db.execute('PRAGMA busy_timeout=15000')
    return g.db

def close_db(exception=None):
    conn = g.pop('db', None)
    if conn is not None:
        conn.close()

def _execute_schema(conn, schema):
    # executescript implicitly commits. Keep schema, seeds and version atomic.
    statement = ''
    for line in schema.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ''
    if statement.strip():
        conn.execute(statement)


def _backup_schema(version):
    database = current_app.config['DATABASE']
    if database == ':memory:':
        return
    folder = Path(database).resolve().parent / 'backups'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ('schema-v' + str(version) + '-' + uuid.uuid4().hex + '.sqlite3')
    source = sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True)
    destination = sqlite3.connect(path)
    try:
        source.backup(destination)
        if destination.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError('The pre-upgrade backup failed validation.')
    finally:
        destination.close()
        source.close()
    try:
        path.chmod(0o600)
    except OSError:
        pass


def init_db():
    conn = get_db()
    if conn.execute('PRAGMA user_version').fetchone()[0] > 4:
        raise RuntimeError('This database requires a newer application version.')
    schema = (Path(__file__).parent / 'schema.sql').read_text(encoding='utf-8')
    # Connection-local switch: reserve the writer, check all foreign keys before
    # commit, and restore enforcement even if initialization fails.
    conn.execute('PRAGMA foreign_keys=OFF')
    try:
        conn.execute('BEGIN IMMEDIATE')
        version = conn.execute('PRAGMA user_version').fetchone()[0]
        if version > 4:
            raise RuntimeError('This database requires a newer application version.')
        if version in (1, 2, 3):
            _backup_schema(version)
        _execute_schema(conn, schema)
        definition = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='reference_values'").fetchone()[0]
        if 'AUTOINCREMENT' not in definition.upper():
            temporary = 'reference_upgrade_' + uuid.uuid4().hex
            desired = re.search(r'CREATE TABLE IF NOT EXISTS reference_values\s*\(.*?\n\);', schema, re.S)
            if desired is None:
                raise RuntimeError('The reference schema definition is missing.')
            conn.execute(desired.group(0).replace('CREATE TABLE IF NOT EXISTS reference_values', 'CREATE TABLE "' + temporary + '"', 1))
            conn.execute('INSERT INTO "' + temporary + '"(id,group_name,code,label,active) SELECT id,group_name,code,label,active FROM reference_values')
            conn.execute('DROP TABLE reference_values')
            conn.execute('ALTER TABLE "' + temporary + '" RENAME TO reference_values')
        if version < 2:
            _seed_references(conn)
        history_columns = {row['name'] for row in conn.execute('PRAGMA table_info(employment_history)')}
        for name, definition in [('deleted_at', 'TEXT'), ('deleted_by', 'INTEGER REFERENCES users(id)'),
                                 ('version', 'INTEGER NOT NULL DEFAULT 1')]:
            if name not in history_columns:
                conn.execute('ALTER TABLE employment_history ADD COLUMN ' + name + ' ' + definition)
        # Existing administrator edits/deletions survive every restart.
        conn.execute("UPDATE reference_values SET active=0 WHERE group_name='employment_types' AND code NOT IN ('full_time','part_time','intern')")
        if conn.execute('PRAGMA foreign_key_check').fetchall():
            raise RuntimeError('Database references need review before this upgrade can complete.')
        conn.execute('PRAGMA user_version=4')
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute('PRAGMA foreign_keys=ON')


def _seed_references(conn):
    references = {**current_app.config['PROFILE'].references, **FIXED_REFERENCES}
    for group, values in references.items():
        if group=='employment_types':
            for code,label in values:
                existing=conn.execute('SELECT id FROM reference_values WHERE group_name=? AND label=? COLLATE NOCASE',
                                      (group,label)).fetchone()
                if existing:
                    conn.execute('UPDATE reference_values SET code=?,active=1 WHERE id=?',(code,existing['id']))
                else:
                    conn.execute('INSERT OR IGNORE INTO reference_values(group_name,code,label,active) VALUES(?,?,?,1)',
                                 (group,code,label))
                    conn.execute('UPDATE reference_values SET active=1 WHERE group_name=? AND code=?',(group,code))
            conn.execute("UPDATE reference_values SET active=0 WHERE group_name='employment_types' AND code NOT IN ('full_time','part_time','intern')")
            continue
        conn.executemany('INSERT OR IGNORE INTO reference_values(group_name,code,label) VALUES(?,?,?)',
                         [(group, code, label) for code, label in values])

def references():
    conn = get_db()
    return {group: [dict(row) for row in conn.execute(
        'SELECT id,code,label,active FROM reference_values WHERE group_name=? ORDER BY label', (group,)
    )] for group in GROUPS}
