from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable

OFFICES = [
    ("software-engineering", "هندسة البرمجيات", "Software Engineering", "complex"),
    ("general-engineering", "الهندسة العامة", "General Engineering", "standard"),
    ("editing-design", "التحرير والتصميم", "Editing & Design", "standard"),
    ("hr-escalation", "الموارد البشرية والتصعيد", "HR & Escalation", "standard"),
    ("research-studies", "البحث والدراسات", "Research & Studies", "standard"),
    ("strategic-planning", "التخطيط الاستراتيجي", "Strategic Planning", "standard"),
    ("quality-assurance", "ضمان الجودة والتدقيق", "Quality Assurance & Audit", "standard"),
    ("legal-compliance", "الشؤون القانونية والامتثال", "Legal & Compliance", "complex"),
    ("finance-accounting", "المالية والمحاسبة", "Finance & Accounting", "complex"),
    ("marketing-content", "التسويق والمحتوى الرقمي", "Marketing & Digital Content", "standard"),
    ("customer-support", "دعم العملاء", "Customer Support", "standard"),
    ("cybersecurity", "الأمن السيبراني", "Cybersecurity", "complex"),
    ("innovation-rnd", "الابتكار والبحث والتطوير", "Innovation & R&D", "standard"),
    ("operations-project-management", "العمليات وإدارة المشاريع", "Operations & Project Management", "standard"),
]

ROLES = [
    ("manager", "مدير المكتب", "Manager AI", "Plans work, classifies complexity, and approves the office plan."),
    ("analyst", "المحلل", "Analyst AI", "Extracts requirements, inputs, constraints, and acceptance criteria."),
    ("research", "الباحث", "Research AI", "Collects evidence and records explicit uncertainties."),
    ("execution", "المنفذ", "Execution AI", "Creates the requested deliverable."),
    ("monitor", "مراقب الجودة", "Monitor AI", "Scores quality and determines whether revision is required."),
    ("reporting", "إعداد التقارير", "Reporting AI", "Formats approved deliverables and report metadata."),
    ("communication", "التواصل", "Communication AI", "Prepares user-facing updates and completion messages."),
]

SCHEMA = [
"""CREATE TABLE IF NOT EXISTS offices (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 slug TEXT NOT NULL UNIQUE,
 name_ar TEXT NOT NULL,
 name_en TEXT NOT NULL,
 complexity TEXT NOT NULL CHECK(complexity IN ('standard','complex')),
 sort_order INTEGER NOT NULL UNIQUE,
 created_at TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS agents (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 office_id INTEGER NOT NULL REFERENCES offices(id) ON DELETE CASCADE,
 role_key TEXT NOT NULL,
 name_ar TEXT NOT NULL,
 name_en TEXT NOT NULL,
 sequence_no INTEGER NOT NULL CHECK(sequence_no BETWEEN 1 AND 7),
 description TEXT NOT NULL,
 UNIQUE(office_id, role_key),
 UNIQUE(office_id, sequence_no)
)""",
"""CREATE TABLE IF NOT EXISTS tasks (
 id TEXT PRIMARY KEY,
 title TEXT NOT NULL,
 description TEXT NOT NULL DEFAULT '',
 office_id INTEGER REFERENCES offices(id),
 status TEXT NOT NULL DEFAULT 'queued',
 current_step INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS pipeline_steps (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 step_no INTEGER NOT NULL,
 agent_role TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending',
 input_summary TEXT NOT NULL DEFAULT '',
 output_summary TEXT NOT NULL DEFAULT '',
 started_at TEXT,
 completed_at TEXT,
 UNIQUE(task_id, step_no)
)""",
"""CREATE TABLE IF NOT EXISTS task_log (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 task_id TEXT REFERENCES tasks(id) ON DELETE CASCADE,
 actor TEXT NOT NULL,
 event_type TEXT NOT NULL,
 message TEXT NOT NULL,
 created_at TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS quality_reviews (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 score INTEGER NOT NULL CHECK(score BETWEEN 0 AND 100),
 passed INTEGER NOT NULL CHECK(passed IN (0,1)),
 feedback TEXT NOT NULL DEFAULT '',
 revision_no INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS evaluation_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 event_type TEXT NOT NULL CHECK(event_type IN ('qa_pass','qa_reject','human_reject','root_cause')),
 score INTEGER CHECK(score BETWEEN 0 AND 100),
 min_score INTEGER CHECK(min_score BETWEEN 0 AND 100),
 reason TEXT NOT NULL DEFAULT '',
 root_cause TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS institutional_lessons (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 source_event TEXT NOT NULL,
 category TEXT NOT NULL DEFAULT 'general',
 lesson TEXT NOT NULL,
 prevention TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS users (
 id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
 is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS consents (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL REFERENCES users(id),
 action TEXT NOT NULL, task_id TEXT, consented INTEGER NOT NULL CHECK(consented IN (0,1)),
 created_at TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS idempotency_keys (
 user_id TEXT NOT NULL REFERENCES users(id), idem_key TEXT NOT NULL,
 request_hash TEXT NOT NULL, response_json TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(user_id, idem_key)
)""",
"""CREATE TABLE IF NOT EXISTS usage_ledger (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL REFERENCES users(id),
 task_id TEXT, kind TEXT NOT NULL, estimated_input_tokens INTEGER NOT NULL DEFAULT 0,
 estimated_output_tokens INTEGER NOT NULL DEFAULT 0, actual_input_tokens INTEGER,
 actual_output_tokens INTEGER, estimated_cost_usd REAL NOT NULL DEFAULT 0,
 actual_cost_usd REAL, status TEXT NOT NULL, created_at TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS security_audit_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 occurred_at TEXT NOT NULL,
 actor TEXT NOT NULL,
 action TEXT NOT NULL,
 target TEXT,
 result TEXT NOT NULL,
 correlation_id TEXT NOT NULL,
 source_ip TEXT,
 metadata_json TEXT NOT NULL DEFAULT '{}'
)""",
"""CREATE TRIGGER IF NOT EXISTS security_audit_no_update
 BEFORE UPDATE ON security_audit_events BEGIN SELECT RAISE(ABORT, 'append_only_audit'); END""",
"""CREATE TRIGGER IF NOT EXISTS security_audit_no_delete
 BEFORE DELETE ON security_audit_events BEGIN SELECT RAISE(ABORT, 'append_only_audit'); END""",
"""CREATE TABLE IF NOT EXISTS package_trials (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL REFERENCES users(id),
 package_key TEXT NOT NULL, activated_at TEXT NOT NULL, expires_at TEXT NOT NULL,
 account_deadline_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active',
 UNIQUE(user_id, package_key)
)""",
"""CREATE TABLE IF NOT EXISTS conversion_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL REFERENCES users(id),
 package_key TEXT NOT NULL, event_name TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'app',
 metadata_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS password_resets (
 token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
 expires_at TEXT NOT NULL, used_at TEXT
)""",
"""CREATE TABLE IF NOT EXISTS task_action_approvals (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 action_digest TEXT NOT NULL,
 summary_json TEXT NOT NULL,
 approved_by TEXT NOT NULL REFERENCES users(id),
 approved_at TEXT NOT NULL,
 UNIQUE(task_id,action_digest)
)""",
"""CREATE TABLE IF NOT EXISTS whatsapp_requests (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 task_id TEXT REFERENCES tasks(id) ON DELETE SET NULL,
 owner_id TEXT NOT NULL REFERENCES users(id),
 customer_ref TEXT NOT NULL,
 request_text TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('received','customer_approved','planned','in_progress','result_ready','result_rejected','final_approved','sent','closed')),
 initial_approved_at TEXT,
 final_approved_at TEXT,
 rejection_reason TEXT,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS whatsapp_approvals (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 request_id INTEGER NOT NULL REFERENCES whatsapp_requests(id) ON DELETE CASCADE,
 approval_type TEXT NOT NULL CHECK(approval_type IN ('execution','final_send')),
 action_digest TEXT NOT NULL,
 summary_json TEXT NOT NULL,
 approved_by TEXT NOT NULL,
 approved_at TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS post_sale_followups (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 request_id INTEGER NOT NULL REFERENCES whatsapp_requests(id) ON DELETE CASCADE,
 followup_type TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending',
 due_at TEXT,
 outcome TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS escalations_reports (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 task_id TEXT REFERENCES tasks(id) ON DELETE CASCADE,
 record_type TEXT NOT NULL CHECK(record_type IN ('hr_escalation','adr','report')),
 title TEXT NOT NULL,
 details TEXT NOT NULL DEFAULT '',
 artifact_path TEXT,
 mime_type TEXT,
 created_at TEXT NOT NULL
)"""
]

def get_db(path: str | Path) -> sqlite3.Connection:
    db = sqlite3.connect(str(path), timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA busy_timeout = 15000")
    return db

def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in db.execute(f"PRAGMA table_info({table})").fetchall()}

def init_db(path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = get_db(path)
    try:
        for statement in SCHEMA:
            db.execute(statement)
        # Safe additive migration pattern for future-compatible columns.
        migrations = {
            "whatsapp_requests": {"owner_id": "TEXT REFERENCES users(id)"},
            "tasks": {
                "owner_id": "TEXT REFERENCES users(id)",
                "priority": "TEXT NOT NULL DEFAULT 'normal'",
                "router_decision": "TEXT NOT NULL DEFAULT ''",
            },
            "agents": {
                "provider": "TEXT NOT NULL DEFAULT 'anthropic'",
                "model_tier": "TEXT NOT NULL DEFAULT 'balanced'",
            },
            "escalations_reports": {
                "metadata_json": "TEXT NOT NULL DEFAULT '{}'",
            },
        }
        for table, columns in migrations.items():
            existing = _columns(db, table)
            for column, declaration in columns.items():
                if column not in existing:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
        db.execute("CREATE INDEX IF NOT EXISTS idx_whatsapp_state_updated ON whatsapp_requests(state,updated_at)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_whatsapp_approval_digest ON whatsapp_approvals(request_id,action_digest)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_followups_due ON post_sale_followups(status,due_at)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_trials_user_status ON package_trials(user_id,status,expires_at)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_conversion_user_created ON conversion_events(user_id,created_at DESC)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_tasks_owner_created ON tasks(owner_id, created_at DESC)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_pipeline_task_step ON pipeline_steps(task_id, step_no)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_log_task_id ON task_log(task_id, id)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_security_audit_time ON security_audit_events(occurred_at DESC)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_evaluation_task ON evaluation_events(task_id, id)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_lessons_category ON institutional_lessons(category, id)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_reports_task_type ON escalations_reports(task_id, record_type, id)")
        db.commit()
    finally:
        db.close()

def seed_canonical_data(db: sqlite3.Connection) -> None:
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for index, (slug, name_ar, name_en, complexity) in enumerate(OFFICES, start=1):
        db.execute(
            """INSERT INTO offices(slug,name_ar,name_en,complexity,sort_order,created_at)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(slug) DO UPDATE SET name_ar=excluded.name_ar,
               name_en=excluded.name_en, complexity=excluded.complexity,
               sort_order=excluded.sort_order""",
            (slug, name_ar, name_en, complexity, index, now),
        )
        office_id = db.execute("SELECT id FROM offices WHERE slug=?", (slug,)).fetchone()["id"]
        for seq, (role_key, role_ar, role_en, description) in enumerate(ROLES, start=1):
            db.execute(
                """INSERT INTO agents(office_id,role_key,name_ar,name_en,sequence_no,description)
                   VALUES(?,?,?,?,?,?)
                   ON CONFLICT(office_id,role_key) DO UPDATE SET
                   name_ar=excluded.name_ar,name_en=excluded.name_en,
                   sequence_no=excluded.sequence_no,description=excluded.description""",
                (office_id, role_key, role_ar, role_en, seq, description),
            )
    db.commit()
