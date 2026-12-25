"""Tenant-local Company Brain and exact-payload human approval primitives.

All functions operate on a caller-supplied tenant SQLite connection. The module
never opens a database itself and never executes an approved action.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from uuid import uuid4

ENTRY_KINDS = {"company_profile", "policy", "process", "preference", "product", "customer_context", "lesson", "other"}
ENTRY_STATUSES = {"pending", "approved", "rejected", "archived"}
APPROVAL_STATUSES = {"pending", "approved", "rejected", "expired"}
MAX_TITLE = 200
MAX_CONTENT = 20000


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def init_company_brain_schema(conn: sqlite3.Connection):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS company_brain_entries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        entry_id TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        content TEXT NOT NULL,
        tags_json TEXT NOT NULL DEFAULT '[]',
        source_ref TEXT,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK(status IN ('pending','approved','rejected','archived')),
        version INTEGER NOT NULL DEFAULT 1,
        content_sha256 TEXT NOT NULL,
        created_by TEXT NOT NULL,
        reviewed_by TEXT,
        review_reason TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        reviewed_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_company_brain_status_kind
        ON company_brain_entries(status, kind, updated_at DESC);
    CREATE TABLE IF NOT EXISTS company_approval_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        approval_id TEXT NOT NULL UNIQUE,
        action_type TEXT NOT NULL,
        action_payload_json TEXT NOT NULL,
        action_sha256 TEXT NOT NULL,
        reason TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK(status IN ('pending','approved','rejected','expired')),
        requester_id TEXT NOT NULL,
        approver_id TEXT,
        approver_role TEXT,
        decision_reason TEXT,
        idempotency_key TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        decided_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_company_approvals_status
        ON company_approval_requests(status, created_at);
    CREATE TABLE IF NOT EXISTS company_governance_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL UNIQUE,
        subject_type TEXT NOT NULL,
        subject_id TEXT NOT NULL,
        event_type TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        actor_role TEXT NOT NULL,
        details_json TEXT NOT NULL,
        occurred_at TEXT NOT NULL
    );
    CREATE TRIGGER IF NOT EXISTS company_governance_events_no_update
    BEFORE UPDATE ON company_governance_events BEGIN
        SELECT RAISE(ABORT, 'company governance events are append-only');
    END;
    CREATE TRIGGER IF NOT EXISTS company_governance_events_no_delete
    BEFORE DELETE ON company_governance_events BEGIN
        SELECT RAISE(ABORT, 'company governance events are append-only');
    END;
    """)


def _event(conn, subject_type, subject_id, event_type, actor_id, actor_role, details):
    conn.execute(
        """INSERT INTO company_governance_events
           (event_id,subject_type,subject_id,event_type,actor_id,actor_role,details_json,occurred_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (uuid4().hex, subject_type, str(subject_id), event_type, str(actor_id),
         str(actor_role), _canonical(details), _now()),
    )


def create_brain_entry(conn, *, kind, title, content, created_by, tags=None, source_ref=None):
    kind = str(kind or "other").strip().lower()
    title = str(title or "").strip()
    content = str(content or "").strip()
    actor = str(created_by or "").strip()
    tags = tags if isinstance(tags, list) else []
    tags = list(dict.fromkeys(str(tag).strip()[:48] for tag in tags if str(tag).strip()))[:20]
    if kind not in ENTRY_KINDS or not title or len(title) > MAX_TITLE:
        raise ValueError("نوع أو عنوان سجل Company Brain غير صالح.")
    if not content or len(content) > MAX_CONTENT or not actor:
        raise ValueError("المحتوى أو هوية منشئ السجل غير صالحين.")
    if source_ref is not None and len(str(source_ref)) > 500:
        raise ValueError("مرجع المصدر أطول من الحد المسموح.")
    payload = {"kind": kind, "title": title, "content": content, "tags": tags, "source_ref": source_ref}
    now, entry_id = _now(), uuid4().hex
    cur = conn.execute(
        """INSERT INTO company_brain_entries
           (entry_id,kind,title,content,tags_json,source_ref,status,version,content_sha256,
            created_by,created_at,updated_at)
           VALUES(?,?,?,?,?,?,'pending',1,?,?,?,?)""",
        (entry_id, kind, title, content, _canonical(tags), source_ref, _digest(payload), actor, now, now),
    )
    _event(conn, "brain_entry", entry_id, "created_pending", actor, "submitter", {"sha256": _digest(payload)})
    return dict(conn.execute("SELECT * FROM company_brain_entries WHERE id=?", (cur.lastrowid,)).fetchone())


def list_brain_entries(conn, *, status="approved", query="", kind=None, limit=50):
    if status not in ENTRY_STATUSES:
        raise ValueError("حالة سجل Company Brain غير صالحة.")
    limit = min(max(int(limit), 1), 100)
    query = str(query or "").strip()[:200]
    clauses, params = ["status=?"], [status]
    if kind:
        if kind not in ENTRY_KINDS:
            raise ValueError("نوع سجل Company Brain غير صالح.")
        clauses.append("kind=?")
        params.append(kind)
    if query:
        clauses.append("(title LIKE ? OR content LIKE ? OR tags_json LIKE ?)")
        params.extend([f"%{query}%"] * 3)
    rows = conn.execute(
        "SELECT * FROM company_brain_entries WHERE " + " AND ".join(clauses) +
        " ORDER BY updated_at DESC,id DESC LIMIT ?", (*params, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def decide_brain_entry(conn, entry_id, *, approve, actor_id, actor_role, expected_version, expected_sha256, reason=""):
    if not isinstance(approve, bool) or not str(actor_id or "").strip():
        raise ValueError("قرار الاعتماد يحتاج هوية وقرارًا صريحًا.")
    row = conn.execute("SELECT * FROM company_brain_entries WHERE entry_id=?", (str(entry_id),)).fetchone()
    if row is None:
        return None
    if row["status"] != "pending":
        raise ValueError("هذا السجل لم يعد قيد الاعتماد.")
    if int(expected_version) != int(row["version"]) or not hmac_compare(str(expected_sha256 or ""), row["content_sha256"]):
        raise ValueError("محتوى السجل تغير بعد عرضه؛ أعد تحميله قبل اتخاذ القرار.")
    status = "approved" if approve else "rejected"
    now = _now()
    conn.execute(
        """UPDATE company_brain_entries SET status=?,reviewed_by=?,review_reason=?,
           reviewed_at=?,updated_at=? WHERE entry_id=? AND status='pending' AND version=? AND content_sha256=?""",
        (status, str(actor_id), str(reason or "")[:1000], now, now, str(entry_id), int(expected_version), row["content_sha256"]),
    )
    if conn.execute("SELECT changes()").fetchone()[0] != 1:
        raise ValueError("تعذر تثبيت القرار بسبب تغيير متزامن.")
    _event(conn, "brain_entry", entry_id, status, actor_id, actor_role,
           {"version": int(expected_version), "content_sha256": row["content_sha256"], "reason": str(reason or "")[:1000]})
    return dict(conn.execute("SELECT * FROM company_brain_entries WHERE entry_id=?", (str(entry_id),)).fetchone())


def hmac_compare(left, right):
    import hmac
    return hmac.compare_digest(str(left), str(right))


def create_approval_request(conn, *, action_type, action_payload, reason, requester_id,
                            idempotency_key, expires_in_hours=24):
    action_type = str(action_type or "").strip()
    requester = str(requester_id or "").strip()
    idem = str(idempotency_key or "").strip()
    reason = str(reason or "").strip()
    if not re.fullmatch(r"[a-z][a-z0-9_.:-]{1,79}", action_type):
        raise ValueError("نوع الإجراء غير صالح.")
    if not requester or not idem or len(idem) > 128 or not reason or len(reason) > 1000:
        raise ValueError("بيانات طلب الاعتماد غير مكتملة.")
    if not isinstance(action_payload, dict) or len(_canonical(action_payload)) > 20000:
        raise ValueError("تفاصيل الإجراء غير صالحة أو أكبر من الحد.")
    try:
        hours = int(expires_in_hours)
    except (TypeError, ValueError):
        raise ValueError("مدة صلاحية الاعتماد غير صالحة.")
    if hours < 1 or hours > 168:
        raise ValueError("مدة صلاحية الاعتماد يجب أن تكون بين ساعة و7 أيام.")
    existing = conn.execute("SELECT * FROM company_approval_requests WHERE idempotency_key=?", (idem,)).fetchone()
    payload_json, payload_hash = _canonical(action_payload), _digest({"action_type": action_type, "payload": action_payload})
    if existing:
        if existing["action_sha256"] != payload_hash or existing["requester_id"] != requester:
            raise ValueError("مفتاح التكرار مستخدم لطلب مختلف.")
        return dict(existing)
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat(timespec="milliseconds")
    expires = (now_dt + timedelta(hours=hours)).isoformat(timespec="milliseconds")
    approval_id = uuid4().hex
    cur = conn.execute(
        """INSERT INTO company_approval_requests
           (approval_id,action_type,action_payload_json,action_sha256,reason,status,
            requester_id,idempotency_key,created_at,expires_at)
           VALUES(?,?,?,?,?,'pending',?,?,?,?)""",
        (approval_id, action_type, payload_json, payload_hash, reason, requester, idem, now, expires),
    )
    _event(conn, "approval", approval_id, "requested", requester, "requester",
           {"action_type": action_type, "action_sha256": payload_hash, "expires_at": expires})
    return dict(conn.execute("SELECT * FROM company_approval_requests WHERE id=?", (cur.lastrowid,)).fetchone())


def list_approval_requests(conn, *, status="pending", limit=50):
    if status not in APPROVAL_STATUSES:
        raise ValueError("حالة طلب الاعتماد غير صالحة.")
    rows = conn.execute(
        """SELECT approval_id,action_type,action_payload_json,action_sha256,reason,status,
                  requester_id,approver_id,approver_role,decision_reason,idempotency_key,
                  created_at,expires_at,decided_at
           FROM company_approval_requests WHERE status=? ORDER BY created_at,id LIMIT ?""",
        (status, min(max(int(limit), 1), 100)),
    ).fetchall()
    return [dict(row) for row in rows]


def decide_approval_request(conn, approval_id, *, approve, actor_id, actor_role,
                            expected_action_sha256, reason=""):
    if not isinstance(approve, bool) or not str(actor_id or "").strip():
        raise ValueError("قرار الاعتماد يحتاج هوية وقرارًا صريحًا.")
    outer_transaction = conn.in_transaction
    savepoint = "company_approval_decision"
    if outer_transaction:
        conn.execute(f"SAVEPOINT {savepoint}")
    else:
        conn.execute("BEGIN IMMEDIATE")
    def rollback_decision():
        if outer_transaction:
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        else:
            conn.rollback()
    def commit_decision():
        if outer_transaction:
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        else:
            conn.commit()
    row = conn.execute("SELECT * FROM company_approval_requests WHERE approval_id=?", (str(approval_id),)).fetchone()
    if row is None:
        rollback_decision()
        return None
    if row["status"] != "pending":
        rollback_decision()
        raise ValueError("طلب الاعتماد لم يعد معلقًا.")
    if not hmac_compare(row["action_sha256"], expected_action_sha256):
        rollback_decision()
        raise ValueError("تفاصيل الإجراء المعروضة لا تطابق النسخة المطلوب اعتمادها.")
    now_dt = datetime.now(timezone.utc)
    if datetime.fromisoformat(row["expires_at"]) <= now_dt:
        conn.execute("UPDATE company_approval_requests SET status='expired',decided_at=? WHERE approval_id=? AND status='pending'", (_now(), str(approval_id)))
        _event(conn, "approval", approval_id, "expired", actor_id, actor_role, {"action_sha256": row["action_sha256"]})
        commit_decision()
        raise ValueError("انتهت صلاحية طلب الاعتماد.")
    status = "approved" if approve else "rejected"
    now = _now()
    conn.execute(
        """UPDATE company_approval_requests SET status=?,approver_id=?,approver_role=?,
           decision_reason=?,decided_at=? WHERE approval_id=? AND status='pending' AND action_sha256=?""",
        (status, str(actor_id), str(actor_role), str(reason or "")[:1000], now,
         str(approval_id), row["action_sha256"]),
    )
    if conn.execute("SELECT changes()").fetchone()[0] != 1:
        rollback_decision()
        raise ValueError("تعذر تثبيت القرار بسبب تغيير متزامن.")
    _event(conn, "approval", approval_id, status, actor_id, actor_role,
           {"action_sha256": row["action_sha256"], "reason": str(reason or "")[:1000]})
    commit_decision()
    return dict(conn.execute("SELECT * FROM company_approval_requests WHERE approval_id=?", (str(approval_id),)).fetchone())
