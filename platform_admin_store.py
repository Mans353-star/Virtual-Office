"""Isolated identity, audit and read-model storage for Mintora platform administrators.

Customer credentials remain exclusively in the tenant identity registry. This database
stores platform-admin credentials plus non-secret, rebuildable customer directory snapshots.
"""
from __future__ import annotations

import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect(path: str) -> sqlite3.Connection:
    target = str(path)
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_platform_admin_db(path: str, bootstrap_username: str = "", bootstrap_password_hash: str = "") -> None:
    target = str(Path(path).resolve())
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(Path(target).parent, 0o700)
    except OSError:
        pass
    with _connect(target) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS platform_admins (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'superadmin' CHECK(role='superadmin'),
                status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','disabled')),
                token_version INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS platform_admin_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_id TEXT,
                action TEXT NOT NULL,
                method TEXT NOT NULL,
                path TEXT NOT NULL,
                status_code INTEGER NOT NULL,
                request_id TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_platform_admin_audit_created
                ON platform_admin_audit(created_at);
            CREATE TRIGGER IF NOT EXISTS platform_admin_audit_no_update
            BEFORE UPDATE ON platform_admin_audit BEGIN
                SELECT RAISE(ABORT, 'platform admin audit is append-only');
            END;
            CREATE TRIGGER IF NOT EXISTS platform_admin_audit_no_delete
            BEFORE DELETE ON platform_admin_audit BEGIN
                SELECT RAISE(ABORT, 'platform admin audit is append-only');
            END;
            CREATE TABLE IF NOT EXISTS audit_chain_checkpoints (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                event_hash TEXT NOT NULL,
                signature TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(tenant_id,event_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_audit_chain_checkpoints_tenant
                ON audit_chain_checkpoints(tenant_id,id);
            CREATE TRIGGER IF NOT EXISTS audit_chain_checkpoints_no_update
            BEFORE UPDATE ON audit_chain_checkpoints BEGIN
                SELECT RAISE(ABORT, 'audit checkpoints are append-only');
            END;
            CREATE TRIGGER IF NOT EXISTS audit_chain_checkpoints_no_delete
            BEFORE DELETE ON audit_chain_checkpoints BEGIN
                SELECT RAISE(ABORT, 'audit checkpoints are append-only');
            END;
            CREATE TABLE IF NOT EXISTS tenant_directory (
                tenant_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                user_count INTEGER NOT NULL DEFAULT 0,
                office_count INTEGER NOT NULL DEFAULT 0,
                trial_status TEXT,
                trial_expires_at TEXT,
                first_package_activation_at TEXT,
                first_paid_at TEXT,
                conversion_velocity_seconds INTEGER,
                synced_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tenant_user_directory (
                user_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                email TEXT NOT NULL,
                role TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                synced_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_tenant_user_directory_tenant
                ON tenant_user_directory(tenant_id, status);
            CREATE TABLE IF NOT EXISTS tenant_office_directory (
                tenant_id TEXT NOT NULL,
                office_id TEXT NOT NULL,
                slug TEXT NOT NULL,
                specialty TEXT NOT NULL,
                provider TEXT,
                model TEXT,
                is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
                synced_at TEXT NOT NULL,
                PRIMARY KEY(tenant_id, office_id)
            );
            CREATE INDEX IF NOT EXISTS idx_tenant_office_directory_tenant
                ON tenant_office_directory(tenant_id, slug);
            """
        )
        directory_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(tenant_directory)").fetchall()
        }
        if "first_package_activation_at" not in directory_columns:
            conn.execute("ALTER TABLE tenant_directory ADD COLUMN first_package_activation_at TEXT")
        if "conversion_velocity_seconds" not in directory_columns:
            conn.execute("ALTER TABLE tenant_directory ADD COLUMN conversion_velocity_seconds INTEGER")
        office_directory_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(tenant_office_directory)").fetchall()
        }
        if "is_active" not in office_directory_columns:
            conn.execute("ALTER TABLE tenant_office_directory ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1))")
        # One-time migration of the existing environment-managed platform admin.
        # Never overwrite a password or role after the first bootstrap.
        username = str(bootstrap_username or "").strip()
        password_hash = str(bootstrap_password_hash or "").strip()
        existing = conn.execute("SELECT 1 FROM platform_admins LIMIT 1").fetchone()
        if not existing and username and password_hash:
            stamp = _now()
            conn.execute(
                """INSERT INTO platform_admins
                   (id,username,password_hash,role,status,token_version,created_at,updated_at)
                   VALUES(?,?,?,'superadmin','active',0,?,?)""",
                (uuid.uuid4().hex, username, password_hash, stamp, stamp),
            )
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass


def authenticate_platform_admin(path: str, username: str, password: str) -> dict | None:
    username = str(username or "").strip()
    if not username or not password:
        return None
    with _connect(path) as conn:
        row = conn.execute(
            """SELECT id,username,password_hash,role,token_version
               FROM platform_admins WHERE username=? COLLATE NOCASE AND status='active'""",
            (username,),
        ).fetchone()
    if not row or not check_password_hash(row["password_hash"], str(password)):
        return None
    result = dict(row)
    result.pop("password_hash", None)
    return result


def validate_platform_admin_session(path: str, admin_id: str, token_version: int) -> bool:
    if not admin_id:
        return False
    with _connect(path) as conn:
        row = conn.execute(
            """SELECT 1 FROM platform_admins
               WHERE id=? AND role='superadmin' AND status='active' AND token_version=?""",
            (str(admin_id), int(token_version)),
        ).fetchone()
    return row is not None


def bootstrap_platform_admin(path: str, username: str, password: str) -> dict:
    clean_username = str(username or "").strip()
    clean_password = str(password or "")
    if not 3 <= len(clean_username) <= 128:
        raise ValueError("Platform admin username must contain 3 to 128 characters")
    if len(clean_password) < 16 or len(clean_password) > 256:
        raise ValueError("Platform admin password must contain 16 to 256 characters")
    admin_id = uuid.uuid4().hex
    stamp = _now()
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM platform_admins LIMIT 1").fetchone():
            raise ValueError("A platform administrator already exists; use reset instead")
        conn.execute(
            """INSERT INTO platform_admins
               (id,username,password_hash,role,status,token_version,created_at,updated_at)
               VALUES(?,?,?,'superadmin','active',0,?,?)""",
            (admin_id, clean_username, generate_password_hash(clean_password), stamp, stamp),
        )
    return {"id": admin_id, "username": clean_username, "role": "superadmin"}


def set_platform_admin_password(path: str, username: str, new_password: str) -> bool:
    password = str(new_password or "")
    if len(password) < 16 or len(password) > 256:
        raise ValueError("Platform admin password must contain 16 to 256 characters")
    with _connect(path) as conn:
        cursor = conn.execute(
            """UPDATE platform_admins
               SET password_hash=?,token_version=token_version+1,updated_at=?
               WHERE username=? COLLATE NOCASE AND status='active'""",
            (generate_password_hash(password), _now(), str(username or "").strip()),
        )
    return cursor.rowcount == 1


def list_platform_admins(path: str) -> list[dict]:
    with _connect(path) as conn:
        rows = conn.execute(
            """SELECT id,username,role,status,created_at,updated_at
               FROM platform_admins ORDER BY created_at"""
        ).fetchall()
    return [dict(row) for row in rows]


def record_platform_admin_audit(path: str, *, admin_id: str | None, action: str,
                                method: str, route: str, status_code: int,
                                request_id: str) -> None:
    with _connect(path) as conn:
        conn.execute(
            """INSERT INTO platform_admin_audit
               (admin_id,action,method,path,status_code,request_id,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (admin_id, str(action or "request")[:80], str(method or "")[:12],
             str(route or "")[:240], int(status_code), str(request_id or uuid.uuid4().hex)[:128], _now()),
        )


def record_audit_checkpoint(path: str, *, tenant_id: str, event_hash: str, signing_key: str | bytes) -> None:
    import hashlib
    import hmac

    raw_key = signing_key.encode("utf-8") if isinstance(signing_key, str) else bytes(signing_key)
    if len(raw_key) < 8 or not tenant_id or len(event_hash) != 64:
        raise ValueError("An audit signing key, tenant ID and SHA-256 event hash are required")
    key = hashlib.sha256(b"mintora-audit-checkpoint-v1\\0" + raw_key).digest()
    message = f"{tenant_id}:{event_hash}".encode("utf-8")
    signature = hmac.new(key, message, hashlib.sha256).hexdigest()
    with _connect(path) as conn:
        conn.execute(
            """INSERT OR IGNORE INTO audit_chain_checkpoints
               (tenant_id,event_hash,signature,created_at) VALUES(?,?,?,?)""",
            (tenant_id, event_hash, signature, _now()),
        )
        stored = conn.execute(
            "SELECT signature FROM audit_chain_checkpoints WHERE tenant_id=? AND event_hash=?",
            (tenant_id, event_hash),
        ).fetchone()
        if not stored or not hmac.compare_digest(stored["signature"], signature):
            raise ValueError("Audit checkpoint conflict or signature mismatch")


def verify_audit_checkpoints(path: str, *, tenant_id: str, signing_key: str | bytes) -> dict:
    import hashlib
    import hmac

    raw_key = signing_key.encode("utf-8") if isinstance(signing_key, str) else bytes(signing_key)
    if len(raw_key) < 8:
        raise ValueError("An audit signing key is required")
    key = hashlib.sha256(b"mintora-audit-checkpoint-v1\\0" + raw_key).digest()
    with _connect(path) as conn:
        rows = conn.execute(
            """SELECT event_hash,signature FROM audit_chain_checkpoints
               WHERE tenant_id=? ORDER BY id""",
            (tenant_id,),
        ).fetchall()
    verified = 0
    for row in rows:
        message = f"{tenant_id}:{row['event_hash']}".encode("utf-8")
        expected = hmac.new(key, message, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, row["signature"]):
            return {"valid": False, "verified": verified, "count": len(rows)}
        verified += 1
    return {"valid": True, "verified": verified, "count": len(rows)}


def list_platform_admin_audit(path: str, limit: int = 100) -> list[dict]:
    safe_limit = max(1, min(int(limit), 500))
    with _connect(path) as conn:
        rows = conn.execute(
            """SELECT id,admin_id,action,method,path,status_code,request_id,created_at
               FROM platform_admin_audit ORDER BY id DESC LIMIT ?""",
            (safe_limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def sync_platform_directory(path: str, tenants: list[dict]) -> None:
    """Refresh a compact, non-secret read model; source-of-truth data stays in tenant DBs."""
    stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for tenant in tenants:
            tenant_id = str(tenant.get("id") or "")
            if not tenant_id:
                continue
            office_count = max(0, int(tenant.get("office_count") or 0))
            if not tenant.get("office_directory_complete", True):
                previous_offices = conn.execute(
                    "SELECT office_count FROM tenant_directory WHERE tenant_id=?", (tenant_id,)
                ).fetchone()
                if previous_offices:
                    office_count = int(previous_offices["office_count"] or 0)
            conn.execute(
                """INSERT INTO tenant_directory
                   (tenant_id,name,status,created_at,user_count,office_count,trial_status,
                    trial_expires_at,first_package_activation_at,first_paid_at,
                    conversion_velocity_seconds,synced_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(tenant_id) DO UPDATE SET
                    name=excluded.name,status=excluded.status,created_at=excluded.created_at,
                    user_count=excluded.user_count,office_count=excluded.office_count,
                    trial_status=excluded.trial_status,trial_expires_at=excluded.trial_expires_at,
                    first_package_activation_at=excluded.first_package_activation_at,
                    first_paid_at=excluded.first_paid_at,
                    conversion_velocity_seconds=excluded.conversion_velocity_seconds,
                    synced_at=excluded.synced_at""",
                (tenant_id, str(tenant.get("name") or "")[:120],
                 str(tenant.get("status") or "unknown")[:24], str(tenant.get("created_at") or ""),
                 max(0, int(tenant.get("user_count") or 0)),
                 office_count, tenant.get("trial_status"), tenant.get("trial_expires_at"),
                 tenant.get("first_package_activation_at"), tenant.get("first_paid_at"),
                 tenant.get("conversion_velocity_seconds"), stamp),
            )
            for user in tenant.get("users") or []:
                user_id = str(user.get("id") or "")
                if not user_id:
                    continue
                conn.execute(
                    """INSERT INTO tenant_user_directory
                       (user_id,tenant_id,email,role,status,created_at,synced_at)
                       VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(user_id) DO UPDATE SET tenant_id=excluded.tenant_id,
                        email=excluded.email,role=excluded.role,status=excluded.status,
                        created_at=excluded.created_at,synced_at=excluded.synced_at""",
                    (user_id, tenant_id, str(user.get("email") or "")[:320],
                     str(user.get("role") or "")[:32], str(user.get("status") or "")[:24],
                     str(user.get("created_at") or ""), stamp),
                )
            if tenant.get("office_directory_complete", True):
                conn.execute("DELETE FROM tenant_office_directory WHERE tenant_id=?", (tenant_id,))
            for office in tenant.get("offices") or []:
                office_id = str(office.get("id") or "")
                if not office_id:
                    continue
                conn.execute(
                    """INSERT INTO tenant_office_directory
                       (tenant_id,office_id,slug,specialty,provider,model,is_active,synced_at)
                       VALUES(?,?,?,?,?,?,?,?)
                       ON CONFLICT(tenant_id,office_id) DO UPDATE SET
                        slug=excluded.slug,specialty=excluded.specialty,provider=excluded.provider,
                        model=excluded.model,is_active=excluded.is_active,synced_at=excluded.synced_at""",
                    (tenant_id, office_id, str(office.get("slug") or "")[:120],
                     str(office.get("specialty") or "")[:160],
                     str(office.get("provider") or "")[:80], str(office.get("model") or "")[:160],
                     1 if office.get("is_active", 1) else 0, stamp),
                )
        conn.execute("DELETE FROM tenant_directory WHERE synced_at<>?", (stamp,))
        conn.execute("DELETE FROM tenant_user_directory WHERE synced_at<>?", (stamp,))
        conn.execute(
            "DELETE FROM tenant_office_directory WHERE tenant_id NOT IN (SELECT tenant_id FROM tenant_directory)"
        )


def platform_directory_snapshot(path: str) -> dict:
    with _connect(path) as conn:
        tenants = [dict(row) for row in conn.execute(
            """SELECT * FROM tenant_directory ORDER BY created_at DESC,tenant_id"""
        ).fetchall()]
        users = [dict(row) for row in conn.execute(
            """SELECT user_id,tenant_id,email,role,status,created_at
               FROM tenant_user_directory ORDER BY tenant_id,email"""
        ).fetchall()]
        offices = [dict(row) for row in conn.execute(
            """SELECT tenant_id,office_id,slug,specialty,provider,model,is_active
               FROM tenant_office_directory ORDER BY tenant_id,slug"""
        ).fetchall()]
    users_by_tenant: dict[str, list[dict]] = {}
    offices_by_tenant: dict[str, list[dict]] = {}
    for user in users:
        users_by_tenant.setdefault(user["tenant_id"], []).append(user)
    for office in offices:
        offices_by_tenant.setdefault(office["tenant_id"], []).append(office)
    for tenant in tenants:
        tenant["users"] = users_by_tenant.get(tenant["tenant_id"], [])
        tenant["offices"] = offices_by_tenant.get(tenant["tenant_id"], [])
    return {"tenants": tenants, "user_count": len(users), "office_count": len(offices)}
