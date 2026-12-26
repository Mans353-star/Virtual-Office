"""Atomic tenant-scoped daily/monthly budget reservations.

Unlimited mode is deny-by-default and requires an explicit, expiring platform approval.
All writes use BEGIN IMMEDIATE so concurrent workers cannot oversubscribe a period.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone


class BudgetBlocked(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect(path):
    conn = sqlite3.connect(str(path), timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=20000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_budget_ledger(path):
    with _connect(path) as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS tenant_budget_policies (
            tenant_id TEXT PRIMARY KEY,
            daily_limit_units INTEGER NOT NULL CHECK(daily_limit_units >= 0),
            monthly_limit_units INTEGER NOT NULL CHECK(monthly_limit_units >= 0),
            unlimited_enabled INTEGER NOT NULL DEFAULT 0 CHECK(unlimited_enabled IN (0,1)),
            unlimited_approved_by TEXT,
            unlimited_reason TEXT,
            unlimited_expires_at TEXT,
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS budget_reservations (
            usage_event_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            task_id INTEGER,
            reserved_units INTEGER NOT NULL CHECK(reserved_units > 0),
            actual_units INTEGER,
            budget_day TEXT NOT NULL,
            budget_month TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('pending','submitted','settled','released','review')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_budget_period
            ON budget_reservations(tenant_id,budget_day,budget_month,state);
        CREATE TABLE IF NOT EXISTS budget_audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant_id TEXT NOT NULL,
            usage_event_id TEXT,
            actor_user_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            details TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS budget_policy_approval_applications (
            approval_ref TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            request_sha256 TEXT NOT NULL,
            result_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS budget_audit_no_update
            BEFORE UPDATE ON budget_audit_events
            BEGIN SELECT RAISE(ABORT,'budget audit is append-only'); END;
        CREATE TRIGGER IF NOT EXISTS budget_audit_no_delete
            BEFORE DELETE ON budget_audit_events
            BEGIN SELECT RAISE(ABORT,'budget audit is append-only'); END;
        """)


def _audit(conn, tenant_id, event_id, actor, event_type, details, now):
    conn.execute(
        """INSERT INTO budget_audit_events
           (tenant_id,usage_event_id,actor_user_id,event_type,details,created_at)
           VALUES(?,?,?,?,?,?)""",
        (tenant_id, event_id, str(actor or "system")[:120], event_type, str(details)[:1000], now),
    )


def set_tenant_budget_policy(
    path, tenant_id, *, daily_limit_units, monthly_limit_units,
    actor_user_id, reason, unlimited_enabled=False, approval_ref=None,
    unlimited_expires_at=None,
):
    tenant_id = str(tenant_id or "").strip()
    reason = str(reason or "").strip()
    actor = str(actor_user_id or "").strip()
    approval_ref = str(approval_ref or "").strip()
    if not tenant_id or len(tenant_id) > 160 or not actor or not reason:
        raise ValueError("tenant, actor and reason are required")
    if approval_ref and len(approval_ref) > 128:
        raise ValueError("approval_ref is too long")
    if isinstance(daily_limit_units, bool) or not isinstance(daily_limit_units, int) or daily_limit_units < 0:
        raise ValueError("daily_limit_units must be a non-negative integer")
    if isinstance(monthly_limit_units, bool) or not isinstance(monthly_limit_units, int) or monthly_limit_units < 0:
        raise ValueError("monthly_limit_units must be a non-negative integer")
    if not unlimited_enabled and (daily_limit_units <= 0 or monthly_limit_units <= 0):
        raise ValueError("finite policies require positive daily and monthly limits; unlimited needs explicit approval")
    expiry = None
    if unlimited_enabled:
        if not approval_ref or not str(unlimited_expires_at or "").strip():
            raise ValueError("unlimited requires an approval reference and expiry")
        try:
            expiry_dt = datetime.fromisoformat(str(unlimited_expires_at).replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("unlimited expiry must be ISO-8601") from exc
        if expiry_dt.tzinfo is None or expiry_dt <= datetime.now(timezone.utc):
            raise ValueError("unlimited expiry must be a future timezone-aware timestamp")
        expiry = expiry_dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    if approval_ref:
        reason = reason + " | approval_ref=" + approval_ref
    request_data = {
        "tenant_id": tenant_id, "daily_limit_units": daily_limit_units,
        "monthly_limit_units": monthly_limit_units, "unlimited_enabled": bool(unlimited_enabled),
        "unlimited_expires_at": expiry, "actor_user_id": actor, "reason": reason,
    }
    request_sha = hashlib.sha256(
        json.dumps(request_data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    init_budget_ledger(path)
    now = _now()
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if approval_ref:
            prior = conn.execute(
                "SELECT tenant_id,request_sha256,result_json FROM budget_policy_approval_applications WHERE approval_ref=?",
                (approval_ref,),
            ).fetchone()
            if prior:
                if prior["tenant_id"] != tenant_id or prior["request_sha256"] != request_sha:
                    raise ValueError("approval reference was already applied to a different policy")
                conn.commit()
                return json.loads(prior["result_json"])
        old = conn.execute(
            "SELECT version FROM tenant_budget_policies WHERE tenant_id=?", (tenant_id,)
        ).fetchone()
        version = int(old["version"]) + 1 if old else 1
        conn.execute(
            """INSERT INTO tenant_budget_policies
               (tenant_id,daily_limit_units,monthly_limit_units,unlimited_enabled,
                unlimited_approved_by,unlimited_reason,unlimited_expires_at,version,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(tenant_id) DO UPDATE SET
                 daily_limit_units=excluded.daily_limit_units,
                 monthly_limit_units=excluded.monthly_limit_units,
                 unlimited_enabled=excluded.unlimited_enabled,
                 unlimited_approved_by=excluded.unlimited_approved_by,
                 unlimited_reason=excluded.unlimited_reason,
                 unlimited_expires_at=excluded.unlimited_expires_at,
                 version=excluded.version,updated_at=excluded.updated_at""",
            (tenant_id,daily_limit_units,monthly_limit_units,int(bool(unlimited_enabled)),
             actor if unlimited_enabled else None,reason if unlimited_enabled else None,
             expiry,version,now,now),
        )
        _audit(conn, tenant_id, None, actor, "policy_updated",
               f"daily={daily_limit_units};monthly={monthly_limit_units};unlimited={int(bool(unlimited_enabled))};version={version};reason={reason}", now)
        result = {"tenant_id": tenant_id, "daily_limit_units": daily_limit_units,
                  "monthly_limit_units": monthly_limit_units, "unlimited_enabled": bool(unlimited_enabled),
                  "unlimited_expires_at": expiry, "version": version}
        if approval_ref:
            conn.execute(
                """INSERT INTO budget_policy_approval_applications
                   (approval_ref,tenant_id,request_sha256,result_json,created_at) VALUES(?,?,?,?,?)""",
                (approval_ref, tenant_id, request_sha, json.dumps(result, sort_keys=True), now),
            )
        conn.commit()
    return result

def get_tenant_budget_policy(path, tenant_id, *, default_daily, default_monthly):
    init_budget_ledger(path)
    with _connect(path) as conn:
        row = conn.execute(
            "SELECT * FROM tenant_budget_policies WHERE tenant_id=?", (str(tenant_id),)
        ).fetchone()
    if not row:
        return {"tenant_id": str(tenant_id), "daily_limit_units": int(default_daily),
                "monthly_limit_units": int(default_monthly), "unlimited_enabled": False,
                "unlimited_valid": False, "policy_configured": False, "version": 0}
    expiry = row["unlimited_expires_at"]
    valid = bool(row["unlimited_enabled"] and expiry and
                 datetime.fromisoformat(expiry.replace("Z","+00:00")) > datetime.now(timezone.utc))
    return {"tenant_id": str(tenant_id), "daily_limit_units": int(row["daily_limit_units"]),
            "monthly_limit_units": int(row["monthly_limit_units"]),
            "unlimited_enabled": bool(row["unlimited_enabled"]), "unlimited_valid": valid, "policy_configured": True,
            "unlimited_expires_at": expiry, "unlimited_approved_by": row["unlimited_approved_by"],
            "version": int(row["version"])}


def reserve_budget(path, tenant_id, usage_event_id, units, *, task_id=None,
                   default_daily=0, default_monthly=0):
    if isinstance(units, bool) or not isinstance(units, int) or units <= 0:
        raise ValueError("budget reservation units must be a positive integer")
    tenant = str(tenant_id or "").strip()
    event_id = str(usage_event_id or "").strip()
    if not tenant or len(tenant) > 160 or not event_id or len(event_id) > 200:
        raise ValueError("tenant_id and usage_event_id are required")
    init_budget_ledger(path)
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat(timespec="seconds")
    day = now_dt.date().isoformat()
    month = now_dt.strftime("%Y-%m")
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT tenant_id,reserved_units,state FROM budget_reservations WHERE usage_event_id=?",
            (event_id,),
        ).fetchone()
        if existing:
            if existing["tenant_id"] != tenant or int(existing["reserved_units"]) != units:
                raise ValueError("budget reservation idempotency conflict")
            if existing["state"] == "released":
                raise BudgetBlocked("BLOCKED_BUDGET_POLICY", "لا يمكن إعادة استخدام معرف حجز ميزانية تم تحريره.")
            conn.commit()
            return event_id
        policy = conn.execute(
            "SELECT * FROM tenant_budget_policies WHERE tenant_id=?", (tenant,)
        ).fetchone()
        daily = int(policy["daily_limit_units"]) if policy else int(default_daily)
        monthly = int(policy["monthly_limit_units"]) if policy else int(default_monthly)
        unlimited = False
        if policy and policy["unlimited_enabled"] and policy["unlimited_expires_at"]:
            expiry = datetime.fromisoformat(policy["unlimited_expires_at"].replace("Z","+00:00"))
            unlimited = expiry > now_dt and bool(policy["unlimited_approved_by"]) and bool(policy["unlimited_reason"])
        if policy and policy["unlimited_enabled"] and not unlimited:
            raise BudgetBlocked("BLOCKED_BUDGET_POLICY", "تفويض الميزانية غير المحدودة منتهي أو غير صالح.")
        if not policy and (daily <= 0 or monthly <= 0):
            raise BudgetBlocked("BLOCKED_BUDGET_POLICY", "لا توجد سياسة ميزانية يومية وشهرية معتمدة لهذا الحساب.")
        active = ("pending","submitted","settled","review")
        marks = ",".join("?" for _ in active)
        daily_used = int(conn.execute(
            f"SELECT COALESCE(SUM(CASE WHEN state IN ('settled','review') THEN COALESCE(actual_units,reserved_units) ELSE reserved_units END),0) FROM budget_reservations WHERE tenant_id=? AND budget_day=? AND state IN ({marks})",
            (tenant,day,*active),
        ).fetchone()[0] or 0)
        monthly_used = int(conn.execute(
            f"SELECT COALESCE(SUM(CASE WHEN state IN ('settled','review') THEN COALESCE(actual_units,reserved_units) ELSE reserved_units END),0) FROM budget_reservations WHERE tenant_id=? AND budget_month=? AND state IN ({marks})",
            (tenant,month,*active),
        ).fetchone()[0] or 0)
        if not unlimited and daily_used + units > daily:
            raise BudgetBlocked("BLOCKED_DAILY_BUDGET", "تم إيقاف المهمة لتجاوز الميزانية اليومية.")
        if not unlimited and monthly_used + units > monthly:
            raise BudgetBlocked("BLOCKED_MONTHLY_BUDGET", "تم إيقاف المهمة لتجاوز الميزانية الشهرية.")
        conn.execute(
            """INSERT INTO budget_reservations
               (usage_event_id,tenant_id,task_id,reserved_units,budget_day,budget_month,state,created_at,updated_at)
               VALUES(?,?,?,?,?,?,'pending',?,?)""",
            (event_id,tenant,task_id,units,day,month,now,now),
        )
        _audit(conn,tenant,event_id,"system","budget_reserved",
               f"units={units};daily_used_before={daily_used};monthly_used_before={monthly_used};policy_version={int(policy['version']) if policy else 0}",now)
        conn.commit()
    return event_id


def transition_budget_reservation(path, usage_event_id, state, *, actual_units=None, actor_user_id="system"):
    if state not in ("submitted","settled","released","review"):
        raise ValueError("invalid budget reservation state")
    init_budget_ledger(path)
    now = _now()
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM budget_reservations WHERE usage_event_id=?", (str(usage_event_id),)
        ).fetchone()
        if not row:
            return False
        current = row["state"]
        if current in ("settled","released","review"):
            conn.commit()
            return current == state
        if state == "released" and current != "pending":
            conn.rollback()
            return False
        if state == "submitted" and current != "pending":
            conn.rollback()
            return False
        actual = row["reserved_units"] if actual_units is None else actual_units
        if state in ("settled","review") and (
            isinstance(actual,bool) or not isinstance(actual,int) or actual < 0
        ):
            raise ValueError("actual_units must be a non-negative integer")
        conn.execute(
            "UPDATE budget_reservations SET state=?,actual_units=?,updated_at=? WHERE usage_event_id=?",
            (state, actual if state in ("settled","review") else None, now, str(usage_event_id)),
        )
        _audit(conn,row["tenant_id"],str(usage_event_id),actor_user_id,
               "budget_"+state,f"reserved={row['reserved_units']};actual={actual}",now)
        conn.commit()
    return True


def list_budget_reservations(path, *, month=None, stale_minutes=15):
    init_budget_ledger(path)
    with _connect(path) as conn:
        rows = conn.execute(
            """SELECT usage_event_id,tenant_id,task_id,reserved_units,actual_units,
                      budget_day,budget_month,state,created_at,updated_at
               FROM budget_reservations
               WHERE (? IS NULL OR budget_month=?)
               ORDER BY created_at DESC LIMIT 500""",
            (month,month),
        ).fetchall()
    now = datetime.now(timezone.utc)
    result = []
    for row in rows:
        item = dict(row)
        try:
            created = datetime.fromisoformat(item["created_at"].replace("Z","+00:00"))
            item["stale"] = item["state"] in ("pending","submitted") and (now-created).total_seconds() > stale_minutes*60
        except ValueError:
            item["stale"] = True
        result.append(item)
    return result
