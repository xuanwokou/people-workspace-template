PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
 display_name TEXT NOT NULL, password_hash TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('admin','hr','viewer')),
 active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
 session_version INTEGER NOT NULL DEFAULT 1,
 must_change_password INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reference_values (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 group_name TEXT NOT NULL CHECK(group_name IN ('departments','positions','locations','employment_types','statuses')),
 code TEXT NOT NULL, label TEXT NOT NULL,
 active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
 UNIQUE(group_name,code), UNIQUE(group_name,label COLLATE NOCASE)
);
CREATE TABLE IF NOT EXISTS staff (
 id TEXT PRIMARY KEY NOT NULL, staff_id TEXT NOT NULL, staff_id_key TEXT NOT NULL UNIQUE,
 full_name TEXT NOT NULL, full_name_key TEXT NOT NULL,
 email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
 department_id INTEGER NOT NULL REFERENCES reference_values(id),
 position_id INTEGER NOT NULL REFERENCES reference_values(id),
 location_id INTEGER REFERENCES reference_values(id),
 employment_type_id INTEGER REFERENCES reference_values(id),
 status_id INTEGER NOT NULL REFERENCES reference_values(id),
 start_date TEXT NOT NULL, supervisor_id TEXT REFERENCES staff(id),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 created_by INTEGER REFERENCES users(id), updated_by INTEGER REFERENCES users(id),
 version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS staff_department ON staff(department_id);
CREATE INDEX IF NOT EXISTS staff_status ON staff(status_id);
CREATE TABLE IF NOT EXISTS employment_history (
 id INTEGER PRIMARY KEY, staff_id TEXT NOT NULL REFERENCES staff(id),
 change_type TEXT NOT NULL CHECK(change_type IN ('employment','status','department','position','note')),
 effective_date TEXT NOT NULL, description TEXT NOT NULL,
 created_at TEXT NOT NULL, created_by INTEGER REFERENCES users(id),
 deleted_at TEXT, deleted_by INTEGER REFERENCES users(id),
 version INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS audit_events (
 id INTEGER PRIMARY KEY, staff_id TEXT REFERENCES staff(id),
 actor_id INTEGER REFERENCES users(id), action TEXT NOT NULL,
 changes_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_staff ON audit_events(staff_id,id);
CREATE TABLE IF NOT EXISTS api_tokens (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
 created_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL,
 expires_at TEXT NOT NULL, revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS login_attempts (
 id INTEGER PRIMARY KEY, attempt_key TEXT NOT NULL, ip_key TEXT NOT NULL,
 created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS attempts_window ON login_attempts(attempt_key,created_at);
CREATE TABLE IF NOT EXISTS staff_details (
 staff_id TEXT PRIMARY KEY NOT NULL REFERENCES staff(id),
 job_level TEXT NOT NULL DEFAULT '',
 personal_email TEXT NOT NULL DEFAULT '', work_email TEXT NOT NULL DEFAULT '',
 whatsapp TEXT NOT NULL DEFAULT '',
 emergency_contact_name TEXT NOT NULL DEFAULT '',
 emergency_contact_phone TEXT NOT NULL DEFAULT '',
 emergency_contact_relationship TEXT NOT NULL DEFAULT '',
 date_of_birth TEXT NOT NULL DEFAULT '', gender TEXT NOT NULL DEFAULT '',
 current_address TEXT NOT NULL DEFAULT '', previous_position TEXT NOT NULL DEFAULT '',
 assignment_experience TEXT NOT NULL DEFAULT '',
 highest_education TEXT NOT NULL DEFAULT '', field_of_study TEXT NOT NULL DEFAULT '',
 skills TEXT NOT NULL DEFAULT '', certifications TEXT NOT NULL DEFAULT '',
 languages TEXT NOT NULL DEFAULT '', specialization TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS staff_documents (
 id INTEGER PRIMARY KEY, staff_id TEXT NOT NULL REFERENCES staff(id),
 kind TEXT NOT NULL CHECK(kind IN ('id_card','family_card','tax_id','health_insurance','employment_insurance','personnel_detail','code_of_conduct')),
 status TEXT NOT NULL DEFAULT 'not_recorded' CHECK(status IN ('not_recorded','missing','requested','received','verified','not_applicable')),
 document_url TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,
 updated_by INTEGER REFERENCES users(id), UNIQUE(staff_id,kind)
);
-- init_db advances user_version only after schema, data and integrity checks commit.
