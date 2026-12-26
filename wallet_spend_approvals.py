"""Per-task General Manager spend approval for Mintora wallet reservations.

Approvals are separate from customer tariff acceptance. The module never changes
wallet balances; it only authorizes one exact, version-pinned execution quote.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect(path=None):
    target = Path(path or os.environ.get(
        "MINTORA_WALLET_POLICY_DB_PATH", "/var/lib/mintora/wallet_policy.sqlite3"
    ))
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(str(target), timeout=15, isolation_level=None)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS wallet_spend_approvals (
            approval_id TEXT PRIMARY KEY,
            approval_key TEXT NOT NULL UNIQUE,
            tenant_id TEXT NOT NULL,
            task_id INTEGER NOT NULL,
            agent_role TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            estimated_units INTEGER NOT NULL CHECK(estimated_units > 0),
            estimated_input_tokens INTEGER NOT NULL CHECK(estimated_input_tokens >= 0),
            estimated_output_tokens INTEGER NOT NULL CHECK(estimated_output_tokens >= 0),
            policy_version_id TEXT NOT NULL,
            rate_version TEXT NOT NULL,
            quote_sha256 TEXT NOT NULL,
            requester_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN (
                'pending_gm','approved','rejected','executing','submitted','completed'
            )),
            created_at TEXT NOT NULL,
            decided_by TEXT,
            decided_at TEXT,
            decision_reason TEXT,
            execution_token TEXT,
            submitted_at TEXT,
            completed_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_wallet_spend_approvals_status
            ON wallet_spend_approvals(status, created_at);
        CREATE INDEX IF NOT EXISTS idx_wallet_spend_approvals_tenant_task
            ON wallet_spend_approvals(tenant_id, task_id, created_at);
        CREATE TRIGGER IF NOT EXISTS wallet_spend_quote_immutable
            BEFORE UPDATE OF approval_key,tenant_id,task_id,agent_role,provider,model,
                estimated_units,estimated_input_tokens,estimated_output_tokens,
                policy_version_id,rate_version,quote_sha256,requester_id,created_at
            ON wallet_spend_approvals
            BEGIN SELECT RAISE(ABORT, 'wallet spend quote is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS wallet_spend_approval_no_delete
            BEFORE DELETE ON wallet_spend_approvals
            BEGIN SELECT RAISE(ABORT, 'wallet spend approval is immutable'); END;
        CREATE TABLE IF NOT EXISTS wallet_spend_approval_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            approval_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            actor_user_id TEXT NOT NULL,
            details_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS wallet_spend_events_no_update
            BEFORE UPDATE ON wallet_spend_approval_events
            BEGIN SELECT RAISE(ABORT, 'wallet spend audit is append-only'); END;
        CREATE TRIGGER IF NOT EXISTS wallet_spend_events_no_delete
            BEFORE DELETE ON wallet_spend_approval_events
            BEGIN SELECT RAISE(ABORT, 'wallet spend audit is append-only'); END;
    """)
    return conn


def _row(row):
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def create_or_get_spend_approval(*, tenant_id, task_id, agent_role, provider, model,
                                 estimated_units, estimated_input_tokens,
                                 estimated_output_tokens, policy_version_id,
                                 rate_version, quote_sha256, requester_id,
                                 db_path=None):
    tenant = str(tenant_id or "").strip()
    requester = str(requester_id or "").strip()
    role, provider, model = (str(x or "").strip() for x in (agent_role, provider, model))
    policy_id, rate_version = str(policy_version_id or "").strip(), str(rate_version or "").strip()
    quote = str(quote_sha256 or "").strip()
    values = (estimated_units, estimated_input_tokens, estimated_output_tokens)
    if not tenant or not requester or not role or not provider or not model or not policy_id or not rate_version:
        raise ValueError("بيانات طلب اعتماد الإنفاق غير مكتملة.")
    if not quote or len(quote) != 64:
        raise ValueError("بصمة تقدير الإنفاق غير صالحة.")
    if isinstance(task_id, bool) or int(task_id) <= 0:
        raise ValueError("رقم المهمة مطلوب لطلب اعتماد الإنفاق.")
    clean = []
    for value in values:
        if isinstance(value, bool) or int(value) != value or int(value) < 0:
            raise ValueError("تقدير التوكنز أو وحدات Mintora غير صالح.")
        clean.append(int(value))
    if clean[0] <= 0:
        raise ValueError("لا يمكن طلب اعتماد إنفاق بتقدير صفر.")
    payload = {
        "tenant_id": tenant, "task_id": int(task_id), "agent_role": role,
        "provider": provider, "model": model, "estimated_units": clean[0],
        "estimated_input_tokens": clean[1], "estimated_output_tokens": clean[2],
        "policy_version_id": policy_id, "rate_version": rate_version,
        "quote_sha256": quote,
    }
    approval_key = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM wallet_spend_approvals WHERE approval_key=?", (approval_key,)
        ).fetchone()
        if row is None:
            approval_id = uuid4().hex
            now = _now()
            conn.execute(
                """INSERT INTO wallet_spend_approvals
                   (approval_id,approval_key,tenant_id,task_id,agent_role,provider,model,
                    estimated_units,estimated_input_tokens,estimated_output_tokens,
                    policy_version_id,rate_version,quote_sha256,requester_id,status,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pending_gm',?)""",
                (approval_id, approval_key, tenant, int(task_id), role, provider, model,
                 *clean, policy_id, rate_version, quote, requester, now),
            )
            conn.execute(
                """INSERT INTO wallet_spend_approval_events
                   (approval_id,event_type,actor_user_id,details_json,created_at)
                   VALUES(?,'requested',?,?,?)""",
                (approval_id, requester, json.dumps(payload, sort_keys=True), now),
            )
            row = conn.execute(
                "SELECT * FROM wallet_spend_approvals WHERE approval_id=?", (approval_id,)
            ).fetchone()
        conn.commit()
        return _row(row)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_spend_approvals(*, statuses=("pending_gm",), db_path=None, limit=100):
    allowed = {"pending_gm", "approved", "rejected", "executing", "submitted", "completed"}
    selected = tuple(dict.fromkeys(str(x) for x in statuses))
    if not selected or any(x not in allowed for x in selected):
        raise ValueError("حالات طلبات اعتماد الإنفاق غير صالحة.")
    marks = ",".join("?" for _ in selected)
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            f"SELECT * FROM wallet_spend_approvals WHERE status IN ({marks}) ORDER BY created_at ASC LIMIT ?",
            (*selected, max(1, min(int(limit), 200))),
        ).fetchall()
        result = [_row(row) for row in rows]
        for item in result:
            item.pop("execution_token", None)
            item.pop("approval_key", None)
        return result
    finally:
        conn.close()


def decide_spend_approval(approval_id, actor_user_id, *, approve, confirmed,
                          reason="", db_path=None):
    actor = str(actor_user_id or "").strip()
    if not actor or confirmed is not True or not isinstance(approve, bool):
        raise ValueError("قرار المدير العام يحتاج هوية وتأكيدًا صريحًا.")
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM wallet_spend_approvals WHERE approval_id=?", (str(approval_id),)
        ).fetchone()
        if row is None or row["status"] != "pending_gm":
            raise ValueError("طلب الإنفاق غير موجود أو سبق اتخاذ قرار بشأنه.")
        status = "approved" if approve else "rejected"
        now = _now()
        conn.execute(
            """UPDATE wallet_spend_approvals
               SET status=?,decided_by=?,decided_at=?,decision_reason=?
               WHERE approval_id=? AND status='pending_gm'""",
            (status, actor, now, str(reason or "")[:500], str(approval_id)),
        )
        conn.execute(
            """INSERT INTO wallet_spend_approval_events
               (approval_id,event_type,actor_user_id,details_json,created_at)
               VALUES(?,?,?,?,?)""",
            (str(approval_id), "gm_" + status, actor,
             json.dumps({"reason": str(reason or "")[:500]}, ensure_ascii=False), now),
        )
        conn.commit()
        return {"approval_id": str(approval_id), "status": status}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def claim_approved_spend(approval_id, *, db_path=None):
    """Atomically consume one GM approval; an approval can authorize only one call."""
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM wallet_spend_approvals WHERE approval_id=?", (str(approval_id),)
        ).fetchone()
        if row is None or row["status"] != "approved":
            return None
        token, now = uuid4().hex, _now()
        cursor = conn.execute(
            """UPDATE wallet_spend_approvals SET status='executing',execution_token=?
               WHERE approval_id=? AND status='approved'""",
            (token, str(approval_id)),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return None
        conn.execute(
            """INSERT INTO wallet_spend_approval_events
               (approval_id,event_type,actor_user_id,details_json,created_at)
               VALUES(?,'execution_claimed','system',?,?)""",
            (str(approval_id), json.dumps({"execution_token_sha256": hashlib.sha256(token.encode()).hexdigest()}), now),
        )
        conn.commit()
        return {"execution_token": token, "approval": _row(row)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def mark_spend_submitted(approval_id, execution_token, *, db_path=None):
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        now = _now()
        cursor = conn.execute(
            """UPDATE wallet_spend_approvals SET status='submitted',submitted_at=?
               WHERE approval_id=? AND status='executing' AND execution_token=?""",
            (now, str(approval_id), str(execution_token)),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return False
        conn.execute(
            """INSERT INTO wallet_spend_approval_events
               (approval_id,event_type,actor_user_id,details_json,created_at)
               VALUES(?,'provider_submitted','system','{}',?)""",
            (str(approval_id), now),
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def complete_spend_approval(approval_id, execution_token, *, db_path=None):
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        now = _now()
        cursor = conn.execute(
            """UPDATE wallet_spend_approvals SET status='completed',completed_at=?
               WHERE approval_id=? AND status='submitted' AND execution_token=?""",
            (now, str(approval_id), str(execution_token)),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return False
        conn.execute(
            """INSERT INTO wallet_spend_approval_events
               (approval_id,event_type,actor_user_id,details_json,created_at)
               VALUES(?,'execution_completed','system','{}',?)""",
            (str(approval_id), now),
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
