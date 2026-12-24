"""Per-user visibility and switching for tenant-scoped Gmail connections.

OAuth consent/token refresh is deliberately handled by a separate adapter. This
module stores only encrypted refresh-token material supplied by that adapter.
"""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

_ID_RE = re.compile(r"^[a-f0-9]{32}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _valid_id(value: str) -> bool:
    return isinstance(value, str) and bool(_ID_RE.fullmatch(value))


def init_gmail_access_schema(conn: sqlite3.Connection) -> None:
    """Create tenant-local Gmail metadata/ACL tables; no cross-tenant registry."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS gmail_connections (
            id TEXT PRIMARY KEY,
            owner_user_id TEXT NOT NULL,
            provider_subject TEXT NOT NULL,
            email TEXT NOT NULL COLLATE NOCASE,
            refresh_token_ciphertext BLOB NOT NULL,
            scopes_json TEXT NOT NULL,
            visibility_mode TEXT NOT NULL DEFAULT 'private'
                CHECK (visibility_mode IN ('private','shared')),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active','revoked')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(provider_subject)
        )"""
    )
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_gmail_connections_owner
           ON gmail_connections(owner_user_id, status)"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS gmail_connection_access (
            connection_id TEXT NOT NULL REFERENCES gmail_connections(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            granted_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(connection_id, user_id)
        )"""
    )
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_gmail_access_user
           ON gmail_connection_access(user_id, connection_id)"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS gmail_access_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            connection_id TEXT NOT NULL,
            actor_user_id TEXT NOT NULL,
            action TEXT NOT NULL,
            target_user_id TEXT,
            detail TEXT,
            created_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS gmail_quick_reply_allowlist (
            connection_id TEXT NOT NULL REFERENCES gmail_connections(id) ON DELETE CASCADE,
            email TEXT NOT NULL COLLATE NOCASE,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(connection_id,email)
        )"""
    )


def _audit(conn, connection_id, actor_user_id, action, target_user_id=None, detail=None):
    conn.execute(
        """INSERT INTO gmail_access_audit
           (connection_id,actor_user_id,action,target_user_id,detail,created_at)
           VALUES(?,?,?,?,?,?)""",
        (connection_id, actor_user_id, action, target_user_id, detail, _now()),
    )


def register_connection(
    conn: sqlite3.Connection, *, owner_user_id: str, provider_subject: str,
    email: str, refresh_token_ciphertext: bytes, scopes: list[str],
) -> str:
    """Persist a newly OAuth-authorized account; plaintext tokens are rejected."""
    if not owner_user_id or not provider_subject or not isinstance(email, str) or "@" not in email:
        raise ValueError("Invalid Gmail connection identity")
    if not isinstance(refresh_token_ciphertext, (bytes, bytearray)) or not refresh_token_ciphertext:
        raise ValueError("Encrypted refresh-token bytes are required")
    if not isinstance(scopes, list) or not scopes or any(not isinstance(x, str) for x in scopes):
        raise ValueError("Explicit Gmail OAuth scopes are required")
    connection_id = uuid.uuid4().hex
    now = _now()
    conn.execute(
        """INSERT INTO gmail_connections
           (id,owner_user_id,provider_subject,email,refresh_token_ciphertext,
            scopes_json,visibility_mode,status,created_at,updated_at)
           VALUES(?,?,?,?,?,?,'private','active',?,?)""",
        (connection_id, owner_user_id, provider_subject, email.strip().lower(),
         sqlite3.Binary(bytes(refresh_token_ciphertext)),
         json.dumps(sorted(set(scopes))), now, now),
    )
    _audit(conn, connection_id, owner_user_id, "connected_private")
    return connection_id


def list_visible_connections(conn: sqlite3.Connection, user_id: str) -> list[dict[str, Any]]:
    """Return only accounts the current user may see; hidden rows never leak."""
    rows = conn.execute(
        """SELECT c.id,c.email,c.visibility_mode,c.owner_user_id,c.created_at
           FROM gmail_connections c
           WHERE c.status='active' AND (
             c.owner_user_id=? OR (
               c.visibility_mode='shared' AND EXISTS (
                 SELECT 1 FROM gmail_connection_access a
                 WHERE a.connection_id=c.id AND a.user_id=?
               )
             )
           )
           ORDER BY c.created_at,c.id""",
        (user_id, user_id),
    ).fetchall()
    return [
        {"id": row["id"], "email": row["email"],
         "visibility": row["visibility_mode"],
         "is_owner": row["owner_user_id"] == user_id}
        for row in rows
    ]


def grant_connection_access(
    conn: sqlite3.Connection, *, connection_id: str, actor_user_id: str,
    target_user_id: str,
) -> bool:
    if not _valid_id(connection_id) or not target_user_id or target_user_id == actor_user_id:
        return False
    row = conn.execute(
        "SELECT owner_user_id,status FROM gmail_connections WHERE id=?", (connection_id,)
    ).fetchone()
    if not row or row["status"] != "active" or row["owner_user_id"] != actor_user_id:
        return False
    conn.execute(
        """INSERT INTO gmail_connection_access(connection_id,user_id,granted_by,created_at)
           VALUES(?,?,?,?) ON CONFLICT(connection_id,user_id) DO NOTHING""",
        (connection_id, target_user_id, actor_user_id, _now()),
    )
    _audit(conn, connection_id, actor_user_id, "access_granted", target_user_id)
    return True


def revoke_connection_access(
    conn: sqlite3.Connection, *, connection_id: str, actor_user_id: str,
    target_user_id: str,
) -> bool:
    row = conn.execute(
        "SELECT owner_user_id FROM gmail_connections WHERE id=?", (connection_id,)
    ).fetchone()
    if not row or row["owner_user_id"] != actor_user_id:
        return False
    deleted = conn.execute(
        "DELETE FROM gmail_connection_access WHERE connection_id=? AND user_id=?",
        (connection_id, target_user_id),
    ).rowcount
    if deleted:
        _audit(conn, connection_id, actor_user_id, "access_revoked", target_user_id)
    return bool(deleted)


def set_visibility(
    conn: sqlite3.Connection, *, connection_id: str, actor_user_id: str,
    visibility: str,
) -> bool:
    if visibility not in ("private", "shared"):
        raise ValueError("Visibility must be private or shared")
    row = conn.execute(
        "SELECT owner_user_id,status FROM gmail_connections WHERE id=?", (connection_id,)
    ).fetchone()
    if not row or row["status"] != "active" or row["owner_user_id"] != actor_user_id:
        return False
    conn.execute(
        "UPDATE gmail_connections SET visibility_mode=?,updated_at=? WHERE id=?",
        (visibility, _now(), connection_id),
    )
    _audit(conn, connection_id, actor_user_id, "visibility_changed", detail=visibility)
    return True


def can_access_connection(conn: sqlite3.Connection, connection_id: str, user_id: str) -> bool:
    row = conn.execute(
        """SELECT 1 FROM gmail_connections c
           WHERE c.id=? AND c.status='active' AND (
             c.owner_user_id=? OR (
               c.visibility_mode='shared' AND EXISTS (
                 SELECT 1 FROM gmail_connection_access a
                 WHERE a.connection_id=c.id AND a.user_id=?
               )
             )
           )""",
        (connection_id, user_id, user_id),
    ).fetchone()
    return row is not None


def activate_connection(
    conn: sqlite3.Connection, *, connection_id: str, user_id: str,
    session_state: dict,
) -> dict | None:
    """Switch the session to one explicitly visible connection, rechecking ACL."""
    if not _valid_id(connection_id) or not can_access_connection(conn, connection_id, user_id):
        return None
    row = conn.execute(
        "SELECT id,email FROM gmail_connections WHERE id=? AND status='active'",
        (connection_id,),
    ).fetchone()
    session_state["active_gmail_connection_id"] = row["id"]
    _audit(conn, connection_id, user_id, "account_activated")
    return {"id": row["id"], "email": row["email"]}


def get_active_connection(
    conn: sqlite3.Connection, *, user_id: str, session_state: dict,
) -> dict | None:
    connection_id = session_state.get("active_gmail_connection_id")
    if not connection_id or not can_access_connection(conn, connection_id, user_id):
        session_state.pop("active_gmail_connection_id", None)
        return None
    row = conn.execute(
        """SELECT id,email,scopes_json FROM gmail_connections
           WHERE id=? AND status='active'""", (connection_id,)
    ).fetchone()
    if not row:
        session_state.pop("active_gmail_connection_id", None)
        return None
    return {"id": row["id"], "email": row["email"], "scopes": json.loads(row["scopes_json"])}


def revoke_connection(
    conn: sqlite3.Connection, *, connection_id: str, actor_user_id: str,
) -> bool:
    row = conn.execute(
        "SELECT owner_user_id FROM gmail_connections WHERE id=?", (connection_id,)
    ).fetchone()
    if not row or row["owner_user_id"] != actor_user_id:
        return False
    conn.execute(
        "UPDATE gmail_connections SET status='revoked',refresh_token_ciphertext=?,updated_at=? WHERE id=?",
        (sqlite3.Binary(b""), _now(), connection_id),
    )
    conn.execute("DELETE FROM gmail_connection_access WHERE connection_id=?", (connection_id,))
    _audit(conn, connection_id, actor_user_id, "connection_revoked")
    return True



def get_connection_ciphertext(
    conn: sqlite3.Connection, *, connection_id: str, user_id: str,
) -> bytes | None:
    """Return encrypted refresh-token bytes only after rechecking the current user's ACL."""
    if not _valid_id(connection_id) or not can_access_connection(conn, connection_id, user_id):
        return None
    row = conn.execute(
        "SELECT refresh_token_ciphertext FROM gmail_connections WHERE id=? AND status='active'",
        (connection_id,),
    ).fetchone()
    return bytes(row["refresh_token_ciphertext"]) if row else None


def set_quick_reply_allowed(
    conn: sqlite3.Connection, *, connection_id: str, owner_user_id: str,
    email: str, allowed: bool,
) -> bool:
    address = str(email or "").strip().lower()
    if not _valid_id(connection_id) or len(address) > 320 or "@" not in address or any(ch in address for ch in "\r\n"):
        raise ValueError("Invalid email address")
    row = conn.execute(
        "SELECT owner_user_id,status FROM gmail_connections WHERE id=?", (connection_id,)
    ).fetchone()
    if not row or row["status"] != "active" or row["owner_user_id"] != owner_user_id:
        return False
    if allowed:
        conn.execute(
            """INSERT INTO gmail_quick_reply_allowlist(connection_id,email,created_by,created_at)
               VALUES(?,?,?,?) ON CONFLICT(connection_id,email) DO NOTHING""",
            (connection_id, address, owner_user_id, _now()),
        )
        _audit(conn, connection_id, owner_user_id, "quick_reply_allowed", detail=address)
    else:
        conn.execute(
            "DELETE FROM gmail_quick_reply_allowlist WHERE connection_id=? AND email=?",
            (connection_id, address),
        )
        _audit(conn, connection_id, owner_user_id, "quick_reply_removed", detail=address)
    return True


def list_quick_reply_allowlist(
    conn: sqlite3.Connection, *, connection_id: str, owner_user_id: str,
) -> list[str] | None:
    row = conn.execute(
        "SELECT 1 FROM gmail_connections WHERE id=? AND owner_user_id=? AND status='active'",
        (connection_id, owner_user_id),
    ).fetchone()
    if not row:
        return None
    return [
        item["email"] for item in conn.execute(
            "SELECT email FROM gmail_quick_reply_allowlist WHERE connection_id=? ORDER BY email",
            (connection_id,),
        ).fetchall()
    ]


def is_quick_reply_allowed(
    conn: sqlite3.Connection, *, connection_id: str, email: str,
) -> bool:
    row = conn.execute(
        "SELECT 1 FROM gmail_quick_reply_allowlist WHERE connection_id=? AND email=? COLLATE NOCASE",
        (connection_id, str(email or "").strip()),
    ).fetchone()
    return row is not None
