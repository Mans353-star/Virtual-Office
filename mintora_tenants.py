"""Tenant identity registry and isolated SQLite storage for Mintora.

Customer data is stored in one database and one file tree per tenant. The central
registry contains identities and tenant metadata only; it never stores task data.
"""
from __future__ import annotations

import os
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from werkzeug.security import check_password_hash, generate_password_hash

_EMAIL_RE = re.compile(r"^[^\s@]{1,128}@[^\s@]{1,190}\.[^\s@]{2,63}$")
_TENANT_ID_RE = re.compile(r"^[a-f0-9]{32}$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect(registry_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(registry_path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def init_registry(registry_path: str, data_dir: str) -> None:
    Path(registry_path).parent.mkdir(parents=True, exist_ok=True)
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(data_dir, 0o700)
        if os.path.exists(registry_path):
            os.chmod(registry_path, 0o600)
    except OSError:
        pass
    with _connect(registry_path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tenants (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                db_path TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK(status IN ('active','suspended')),
                created_at TEXT NOT NULL,
                first_package_activation_at TEXT,
                trial_expires_at TEXT,
                trial_status TEXT NOT NULL DEFAULT 'not_started'
                    CHECK(trial_status IN ('not_started','active','expired','ineligible','converted')),
                first_paid_at TEXT,
                conversion_velocity_seconds INTEGER
            );
            CREATE TABLE IF NOT EXISTS tenant_users (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES tenants(id),
                email TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('owner','admin','member')),
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK(status IN ('active','disabled')),
                token_version INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_tenant_users_tenant
                ON tenant_users(tenant_id, status);
            """
        )
    with _connect(registry_path) as conn:
        columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(tenants)").fetchall()
        }
        migrations = {
            "first_package_activation_at": "ALTER TABLE tenants ADD COLUMN first_package_activation_at TEXT",
            "trial_expires_at": "ALTER TABLE tenants ADD COLUMN trial_expires_at TEXT",
            "trial_status": "ALTER TABLE tenants ADD COLUMN trial_status TEXT NOT NULL DEFAULT 'not_started'",
            "first_paid_at": "ALTER TABLE tenants ADD COLUMN first_paid_at TEXT",
            "conversion_velocity_seconds": "ALTER TABLE tenants ADD COLUMN conversion_velocity_seconds INTEGER",
        }
        for column, statement in migrations.items():
            if column not in columns:
                conn.execute(statement)
    try:
        os.chmod(registry_path, 0o600)
    except OSError:
        pass


def _safe_tenant_path(tenant_id: str, data_dir: str) -> str:
    if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
        raise ValueError("Invalid tenant identifier")
    root = os.path.realpath(data_dir)
    tenant_root = os.path.realpath(os.path.join(root, tenant_id))
    if os.path.commonpath((root, tenant_root)) != root:
        raise ValueError("Tenant path escaped data directory")
    return os.path.join(tenant_root, "office.db")


def provision_tenant(
    registry_path: str,
    data_dir: str,
    name: str,
    email: str,
    password: str,
) -> dict:
    name = str(name or "").strip()
    email = str(email or "").strip().lower()
    password = str(password or "")
    if not 2 <= len(name) <= 120:
        raise ValueError("Tenant name must contain 2 to 120 characters")
    if not _EMAIL_RE.fullmatch(email):
        raise ValueError("A valid email address is required")
    if len(password) < 12 or len(password) > 256:
        raise ValueError("Password must contain 12 to 256 characters")
    tenant_id = uuid.uuid4().hex
    db_path = _safe_tenant_path(tenant_id, data_dir)
    tenant_root = os.path.dirname(db_path)
    os.makedirs(tenant_root, mode=0o700, exist_ok=False)
    try:
        os.chmod(tenant_root, 0o700)
    except OSError:
        pass
    user_id = uuid.uuid4().hex
    try:
        with _connect(registry_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO tenants(id,name,db_path,status,created_at) VALUES(?,?,?,'active',?)",
                (tenant_id, name, db_path, _utc_now()),
            )
            conn.execute(
                """INSERT INTO tenant_users
                   (id,tenant_id,email,password_hash,role,status,created_at)
                   VALUES(?,?,?,?, 'owner','active',?)""",
                (user_id, tenant_id, email, generate_password_hash(password), _utc_now()),
            )
        return {"tenant_id": tenant_id, "user_id": user_id, "db_path": db_path, "email": email, "name": name}
    except Exception:
        import shutil
        shutil.rmtree(tenant_root, ignore_errors=True)
        raise


def _as_utc(value: datetime | str | None = None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def activate_first_package(
    registry_path: str, tenant_id: str, now: datetime | str | None = None,
) -> dict:
    if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
        raise ValueError("Invalid tenant identifier")
    activation = _as_utc(now)
    with _connect(registry_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT status,created_at,first_package_activation_at,
                      trial_expires_at,trial_status,first_paid_at
               FROM tenants WHERE id=?""",
            (tenant_id,),
        ).fetchone()
        if not row:
            raise ValueError("Tenant does not exist")
        if row["status"] != "active":
            raise ValueError("Suspended tenants cannot activate packages")
        if row["first_package_activation_at"]:
            return {
                "first_package_activation_at": row["first_package_activation_at"],
                "trial_expires_at": row["trial_expires_at"],
                "trial_status": row["trial_status"],
            }
        created_at = _as_utc(row["created_at"])
        activation_text = activation.isoformat(timespec="seconds")
        if row["first_paid_at"]:
            trial_status = "converted"
            expires_text = None
        elif activation > created_at + timedelta(days=14):
            trial_status = "ineligible"
            expires_text = None
        else:
            trial_status = "active"
            expires_text = (activation + timedelta(days=7)).isoformat(timespec="seconds")
        conn.execute(
            """UPDATE tenants SET first_package_activation_at=?,
               trial_expires_at=?,trial_status=? WHERE id=?""",
            (activation_text, expires_text, trial_status, tenant_id),
        )
    return {
        "first_package_activation_at": activation_text,
        "trial_expires_at": expires_text,
        "trial_status": trial_status,
    }


def get_trial_status(
    registry_path: str, tenant_id: str, now: datetime | str | None = None,
) -> dict | None:
    if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
        return None
    current = _as_utc(now)
    with _connect(registry_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT first_package_activation_at,trial_expires_at,trial_status,
                      first_paid_at,conversion_velocity_seconds
               FROM tenants WHERE id=?""",
            (tenant_id,),
        ).fetchone()
        if not row:
            return None
        status = row["trial_status"]
        if status == "active" and row["trial_expires_at"] and current >= _as_utc(row["trial_expires_at"]):
            status = "expired"
            conn.execute("UPDATE tenants SET trial_status='expired' WHERE id=?", (tenant_id,))
        return {
            "first_package_activation_at": row["first_package_activation_at"],
            "trial_expires_at": row["trial_expires_at"],
            "trial_status": status,
            "first_paid_at": row["first_paid_at"],
            "conversion_velocity_seconds": row["conversion_velocity_seconds"],
        }


def record_first_paid_conversion(
    registry_path: str, tenant_id: str, paid_at: datetime | str | None = None,
) -> dict:
    if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
        raise ValueError("Invalid tenant identifier")
    payment_time = _as_utc(paid_at)
    payment_text = payment_time.isoformat(timespec="seconds")
    with _connect(registry_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT first_package_activation_at,first_paid_at FROM tenants WHERE id=?",
            (tenant_id,),
        ).fetchone()
        if not row:
            raise ValueError("Tenant does not exist")
        if row["first_paid_at"]:
            return {
                "first_paid_at": row["first_paid_at"],
                "conversion_velocity_seconds": conn.execute(
                    "SELECT conversion_velocity_seconds FROM tenants WHERE id=?",
                    (tenant_id,),
                ).fetchone()["conversion_velocity_seconds"],
            }
        velocity = None
        if row["first_package_activation_at"]:
            velocity = max(0, int(
                (_as_utc(payment_time) - _as_utc(row["first_package_activation_at"])).total_seconds()
            ))
        conn.execute(
            """UPDATE tenants SET first_paid_at=?,conversion_velocity_seconds=?,
               trial_status=CASE WHEN first_package_activation_at IS NOT NULL
                                 THEN 'converted' ELSE trial_status END
               WHERE id=?""",
            (payment_text, velocity, tenant_id),
        )
    return {
        "first_paid_at": payment_text,
        "conversion_velocity_seconds": velocity,
    }


def authenticate_user(registry_path: str, email: str, password: str):
    email = str(email or "").strip().lower()
    if not email or not password:
        return None
    with _connect(registry_path) as conn:
        row = conn.execute(
            """SELECT u.id AS user_id,u.tenant_id,u.email,u.password_hash,u.role,
                      u.token_version,t.name AS tenant_name
               FROM tenant_users u JOIN tenants t ON t.id=u.tenant_id
               WHERE u.email=? COLLATE NOCASE AND u.status='active' AND t.status='active'""",
            (email,),
        ).fetchone()
    if not row or not check_password_hash(row["password_hash"], password):
        return None
    result = dict(row)
    result.pop("password_hash", None)
    return result


def resolve_tenant_db_path(registry_path: str, data_dir: str, tenant_id: str) -> str | None:
    if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
        return None
    with _connect(registry_path) as conn:
        row = conn.execute(
            "SELECT db_path FROM tenants WHERE id=? AND status='active'",
            (tenant_id,),
        ).fetchone()
    if not row:
        return None
    expected = os.path.realpath(_safe_tenant_path(tenant_id, data_dir))
    actual = os.path.realpath(row["db_path"])
    if actual != expected:
        return None
    return actual


def validate_user_session(
    registry_path: str,
    tenant_id: str,
    user_id: str,
    token_version: int,
) -> bool:
    if not tenant_id or not user_id:
        return False
    with _connect(registry_path) as conn:
        row = conn.execute(
            """SELECT 1 FROM tenant_users u JOIN tenants t ON t.id=u.tenant_id
               WHERE u.id=? AND u.tenant_id=? AND u.token_version=?
                 AND u.status='active' AND t.status='active'""",
            (user_id, tenant_id, int(token_version)),
        ).fetchone()
    return row is not None


def active_tenant_db_paths(registry_path: str, data_dir: str) -> list[str]:
    with _connect(registry_path) as conn:
        ids = [row["id"] for row in conn.execute(
            "SELECT id FROM tenants WHERE status='active' ORDER BY created_at"
        ).fetchall()]
    return [
        path for tenant_id in ids
        if (path := resolve_tenant_db_path(registry_path, data_dir, tenant_id))
    ]


def tenant_label(registry_path: str, tenant_id: str) -> str | None:
    if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
        return None
    with _connect(registry_path) as conn:
        row = conn.execute(
            "SELECT name FROM tenants WHERE id=? AND status='active'", (tenant_id,)
        ).fetchone()
    return row["name"] if row else None


def suspend_tenant(registry_path: str, tenant_id: str) -> None:
    if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
        return
    with _connect(registry_path) as conn:
        conn.execute("UPDATE tenants SET status='suspended' WHERE id=?", (tenant_id,))



def list_tenants(registry_path: str) -> list[dict]:
    with _connect(registry_path) as conn:
        rows = conn.execute(
            """SELECT t.id,t.name,t.status,t.created_at,t.first_package_activation_at,
                      t.trial_expires_at,t.trial_status,t.first_paid_at,t.conversion_velocity_seconds,
                      COUNT(u.id) AS user_count
               FROM tenants t LEFT JOIN tenant_users u ON u.tenant_id=t.id
               GROUP BY t.id ORDER BY t.created_at DESC"""
        ).fetchall()
    return [dict(row) for row in rows]


def set_tenant_status(registry_path: str, tenant_id: str, status: str) -> bool:
    if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
        return False
    if status not in ("active", "suspended"):
        raise ValueError("Tenant status must be active or suspended")
    with _connect(registry_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status FROM tenants WHERE id=?", (tenant_id,)).fetchone()
        if not row:
            return False
        if row["status"] != status:
            conn.execute("UPDATE tenants SET status=? WHERE id=?", (status, tenant_id))
            # Revocation must survive reactivation: never resurrect previously issued sessions.
            conn.execute(
                "UPDATE tenant_users SET token_version=token_version+1 WHERE tenant_id=?",
                (tenant_id,),
            )
    return True


def reset_user_password(registry_path: str, tenant_id: str, user_id: str, new_password: str) -> bool:
    new_password = str(new_password or "")
    if len(new_password) < 12 or len(new_password) > 256:
        raise ValueError("Password must contain 12 to 256 characters")
    if not all(isinstance(value, str) and _TENANT_ID_RE.fullmatch(value) for value in (tenant_id, user_id)):
        return False
    with _connect(registry_path) as conn:
        cur = conn.execute(
            """UPDATE tenant_users SET password_hash=?,token_version=token_version+1
               WHERE id=? AND tenant_id=? AND status='active'""",
            (generate_password_hash(new_password), user_id, tenant_id),
        )
    return cur.rowcount == 1


def change_user_password(registry_path: str, tenant_id: str, user_id: str,
                         current_password: str, new_password: str) -> bool:
    new_password = str(new_password or "")
    if len(new_password) < 12 or len(new_password) > 256:
        raise ValueError("Password must contain 12 to 256 characters")
    with _connect(registry_path) as conn:
        row = conn.execute(
            """SELECT password_hash FROM tenant_users
               WHERE id=? AND tenant_id=? AND status='active'""",
            (user_id, tenant_id),
        ).fetchone()
        if not row or not check_password_hash(row["password_hash"], str(current_password or "")):
            return False
        conn.execute(
            """UPDATE tenant_users SET password_hash=?,token_version=token_version+1
               WHERE id=? AND tenant_id=? AND status='active'""",
            (generate_password_hash(new_password), user_id, tenant_id),
        )
    return True



def list_tenant_users(registry_path: str, tenant_id: str) -> list[dict]:
    if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
        return []
    with _connect(registry_path) as conn:
        rows = conn.execute(
            """SELECT id,email,role,status,created_at FROM tenant_users
               WHERE tenant_id=? ORDER BY created_at""",
            (tenant_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def create_tenant_user(registry_path: str, tenant_id: str, email: str,
                       password: str, role: str = "member") -> dict:
    email = str(email or "").strip().lower()
    password = str(password or "")
    if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
        raise ValueError("Invalid tenant identifier")
    if not _EMAIL_RE.fullmatch(email):
        raise ValueError("A valid email address is required")
    if len(password) < 12 or len(password) > 256:
        raise ValueError("Password must contain 12 to 256 characters")
    if role not in ("admin", "member"):
        raise ValueError("Only admin or member roles can be assigned")
    user_id = uuid.uuid4().hex
    with _connect(registry_path) as conn:
        tenant = conn.execute(
            "SELECT 1 FROM tenants WHERE id=? AND status='active'", (tenant_id,)
        ).fetchone()
        if not tenant:
            raise ValueError("Tenant is not active")
        conn.execute(
            """INSERT INTO tenant_users
               (id,tenant_id,email,password_hash,role,status,created_at)
               VALUES(?,?,?,?,?,'active',?)""",
            (user_id, tenant_id, email, generate_password_hash(password), role, _utc_now()),
        )
    return {"id": user_id, "email": email, "role": role, "status": "active"}


def set_tenant_user_status(registry_path: str, tenant_id: str, user_id: str,
                           status: str) -> bool:
    if status not in ("active", "disabled"):
        raise ValueError("User status must be active or disabled")
    if not all(isinstance(value, str) and _TENANT_ID_RE.fullmatch(value)
               for value in (tenant_id, user_id)):
        return False
    with _connect(registry_path) as conn:
        row = conn.execute(
            "SELECT role,status FROM tenant_users WHERE id=? AND tenant_id=?",
            (user_id, tenant_id),
        ).fetchone()
        if not row or row["role"] == "owner":
            return False
        if row["status"] != status:
            conn.execute(
                """UPDATE tenant_users SET status=?,token_version=token_version+1
                   WHERE id=? AND tenant_id=?""",
                (status, user_id, tenant_id),
            )
    return True
