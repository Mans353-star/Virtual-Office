"""Fair, shared daily allocation for OpenRouter free-tier requests.

The capacity is supplied by the platform operator from the provider account's
current limit. Zero/unset capacity fails closed. State lives beside commercial
policy workflow data, never in the wallet balance ledger.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path


def _path(path=None):
    return Path(path or os.environ.get(
        "MINTORA_WALLET_POLICY_DB_PATH",
        "/var/lib/mintora/wallet_policy.sqlite3",
    ))


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect(path=None):
    target = _path(path)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(str(target), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS openrouter_free_quota_requests (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            quota_day TEXT NOT NULL,
            tenant_id TEXT NOT NULL,
            request_id TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('pending','reserved','submitted','consumed','released')),
            requested_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(quota_day, tenant_id),
            UNIQUE(quota_day, request_id)
        );
        CREATE INDEX IF NOT EXISTS idx_openrouter_free_quota_queue
            ON openrouter_free_quota_requests(quota_day, state, sequence);
        CREATE TABLE IF NOT EXISTS openrouter_free_quota_tenant_stats (
            tenant_id TEXT PRIMARY KEY,
            last_served_day TEXT,
            served_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS openrouter_free_quota_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            quota_day TEXT NOT NULL,
            tenant_id TEXT NOT NULL,
            request_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS openrouter_free_quota_events_no_update
            BEFORE UPDATE ON openrouter_free_quota_events
            BEGIN SELECT RAISE(ABORT, 'OpenRouter quota audit is append-only'); END;
        CREATE TRIGGER IF NOT EXISTS openrouter_free_quota_events_no_delete
            BEFORE DELETE ON openrouter_free_quota_events
            BEGIN SELECT RAISE(ABORT, 'OpenRouter quota audit is append-only'); END;
        CREATE TRIGGER IF NOT EXISTS openrouter_free_quota_no_delete
            BEFORE DELETE ON openrouter_free_quota_requests
            BEGIN SELECT RAISE(ABORT, 'OpenRouter quota history is append-only'); END;
    """)
    return conn


def _allocate(conn, quota_day, capacity):
    consumed = int(conn.execute(
        "SELECT COUNT(*) FROM openrouter_free_quota_requests WHERE quota_day=? AND state='consumed'",
        (quota_day,),
    ).fetchone()[0])
    reserved = int(conn.execute(
        "SELECT COUNT(*) FROM openrouter_free_quota_requests WHERE quota_day=? AND state IN ('reserved','submitted')",
        (quota_day,),
    ).fetchone()[0])
    slots = max(0, capacity - consumed - reserved)
    if slots:
        rows = conn.execute(
            """SELECT q.sequence,q.tenant_id FROM openrouter_free_quota_requests q
               LEFT JOIN openrouter_free_quota_tenant_stats s ON s.tenant_id=q.tenant_id
               WHERE q.quota_day=? AND q.state='pending'
               ORDER BY COALESCE(s.last_served_day,''),q.sequence LIMIT ?""",
            (quota_day, slots),
        ).fetchall()
        for row in rows:
            stamp = _now()
            conn.execute(
                "UPDATE openrouter_free_quota_requests SET state='reserved',updated_at=? WHERE sequence=? AND state='pending'",
                (stamp, int(row["sequence"])),
            )
            conn.execute(
                """INSERT INTO openrouter_free_quota_events
                   (quota_day,tenant_id,request_id,event_type,created_at)
                   SELECT quota_day,tenant_id,request_id,'allocated',?
                   FROM openrouter_free_quota_requests WHERE sequence=?""",
                (stamp, int(row["sequence"])),
            )
    return consumed, int(conn.execute(
        "SELECT COUNT(*) FROM openrouter_free_quota_requests WHERE quota_day=? AND state IN ('reserved','submitted')",
        (quota_day,),
    ).fetchone()[0])


def reserve_daily_free_request(tenant_id, request_id, capacity, *, quota_day=None, path=None):
    tenant = str(tenant_id or "").strip()
    request = str(request_id or "").strip()
    if not tenant or len(tenant) > 160 or not request or len(request) > 200:
        raise ValueError("tenant_id and request_id are required and must be bounded")
    if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 0:
        raise ValueError("capacity must be a non-negative integer")
    day = str(quota_day or date.today().isoformat())
    date.fromisoformat(day)
    conn = _connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if capacity == 0:
            conn.commit()
            return {"state": "disabled", "allocated": False, "capacity": 0}
        existing = conn.execute(
            "SELECT * FROM openrouter_free_quota_requests WHERE quota_day=? AND tenant_id=?",
            (day, tenant),
        ).fetchone()
        if existing:
            if existing["request_id"] != request:
                conn.commit()
                return {"state": "already_requested_today", "allocated": False, "capacity": capacity}
        else:
            stamp = _now()
            conn.execute(
                """INSERT INTO openrouter_free_quota_requests
                   (quota_day,tenant_id,request_id,state,requested_at,updated_at)
                   VALUES(?,?,?,'pending',?,?)""",
                (day, tenant, request, stamp, stamp),
            )
            conn.execute(
                """INSERT INTO openrouter_free_quota_events
                   (quota_day,tenant_id,request_id,event_type,created_at)
                   VALUES(?,?,?,'requested',?)""",
                (day, tenant, request, stamp),
            )
        consumed, reserved = _allocate(conn, day, capacity)
        row = conn.execute(
            "SELECT state,sequence FROM openrouter_free_quota_requests WHERE quota_day=? AND tenant_id=?",
            (day, tenant),
        ).fetchone()
        position = None
        if row["state"] == "pending":
            position = int(conn.execute(
                """SELECT COUNT(*) FROM openrouter_free_quota_requests
                   WHERE quota_day=? AND state='pending' AND sequence<=?""",
                (day, int(row["sequence"])),
            ).fetchone()[0])
        conn.commit()
        return {
            "state": row["state"], "allocated": row["state"] == "reserved",
            "capacity": capacity, "consumed": consumed, "reserved": reserved,
            "queue_position": position,
        }
    finally:
        conn.close()


def transition_daily_free_request(tenant_id, request_id, state, *, quota_day=None, capacity=0, path=None):
    tenant = str(tenant_id or "").strip()
    request = str(request_id or "").strip()
    day = str(quota_day or date.today().isoformat())
    date.fromisoformat(day)
    if state not in ("submitted", "consumed", "released"):
        raise ValueError("state must be submitted, consumed or released")
    if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 0:
        raise ValueError("capacity must be a non-negative integer")
    conn = _connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT state FROM openrouter_free_quota_requests WHERE quota_day=? AND tenant_id=? AND request_id=?",
            (day, tenant, request),
        ).fetchone()
        if not row:
            conn.rollback()
            return False
        if row["state"] in ("consumed", "released"):
            conn.commit()
            return row["state"] == state
        if state == "submitted" and row["state"] != "reserved":
            conn.rollback()
            return False
        if state == "consumed" and row["state"] != "submitted":
            conn.rollback()
            return False
        if state == "released" and row["state"] != "reserved":
            conn.rollback()
            return False
        stamp = _now()
        conn.execute(
            "UPDATE openrouter_free_quota_requests SET state=?,updated_at=? WHERE quota_day=? AND tenant_id=? AND request_id=?",
            (state, stamp, day, tenant, request),
        )
        conn.execute(
            """INSERT INTO openrouter_free_quota_events
               (quota_day,tenant_id,request_id,event_type,created_at)
               VALUES(?,?,?,?,?)""",
            (day, tenant, request, state, stamp),
        )
        if state == "consumed":
            conn.execute(
                """INSERT INTO openrouter_free_quota_tenant_stats(tenant_id,last_served_day,served_count)
                   VALUES(?,?,1)
                   ON CONFLICT(tenant_id) DO UPDATE SET
                     last_served_day=excluded.last_served_day,
                     served_count=openrouter_free_quota_tenant_stats.served_count+1""",
                (tenant, day),
            )
        elif state == "released":
            _allocate(conn, day, capacity)
        conn.commit()
        return True
    finally:
        conn.close()
