"""Foundational scoped RBAC schema for Mintora.

This module is deliberately additive: it creates a dedicated identity/authorization
database and does not rewrite legacy tenant identities or platform-admin credentials.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from werkzeug.security import generate_password_hash

EMAIL_RE = re.compile(r"^[^\s@]{1,128}@[^\s@]{1,190}\.[^\s@]{2,63}$")
PASSWORD_MIN_LENGTH = 16
ROLE_DEFINITIONS = (
    ("super_admin", "Platform Admin / Super Admin", "platform"),
    ("security_reviewer", "Security Reviewer", "platform"),
    ("auditor", "Auditor", "platform"),
    ("organization_admin", "Organization Admin", "organization"),
    ("location_manager", "Location Manager", "location"),
    ("client_worker", "Client / Worker", "department"),
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: str) -> sqlite3.Connection:
    target = str(Path(path).expanduser().resolve())
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def init_rbac_db(path: str) -> None:
    """Create or safely upgrade the RBAC schema and immutable system roles."""
    target = str(Path(path).expanduser().resolve())
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(Path(target).parent, 0o700)
    except OSError:
        pass
    with connect(target) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 2 AND 160),
                slug TEXT NOT NULL COLLATE NOCASE UNIQUE,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK(status IN ('active','suspended','archived')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS locations (
                id TEXT PRIMARY KEY,
                organization_id TEXT NOT NULL,
                name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 2 AND 160),
                slug TEXT NOT NULL COLLATE NOCASE,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK(status IN ('active','suspended','archived')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(organization_id, slug),
                UNIQUE(id, organization_id),
                FOREIGN KEY(organization_id) REFERENCES organizations(id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS departments (
                id TEXT PRIMARY KEY,
                organization_id TEXT NOT NULL,
                location_id TEXT NOT NULL,
                name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 2 AND 160),
                slug TEXT NOT NULL COLLATE NOCASE,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK(status IN ('active','suspended','archived')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(location_id, slug),
                UNIQUE(id, organization_id, location_id),
                FOREIGN KEY(location_id, organization_id)
                    REFERENCES locations(id, organization_id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL COLLATE NOCASE UNIQUE,
                display_name TEXT NOT NULL CHECK(length(trim(display_name)) BETWEEN 1 AND 160),
                password_hash TEXT NOT NULL,
                token_version INTEGER NOT NULL DEFAULT 0 CHECK(token_version >= 0),
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending','active','suspended','disabled')),
                organization_id TEXT,
                location_id TEXT,
                department_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                CHECK(
                    (organization_id IS NULL AND location_id IS NULL AND department_id IS NULL)
                    OR (organization_id IS NOT NULL AND location_id IS NULL AND department_id IS NULL)
                    OR (organization_id IS NOT NULL AND location_id IS NOT NULL AND department_id IS NULL)
                    OR (organization_id IS NOT NULL AND location_id IS NOT NULL AND department_id IS NOT NULL)
                ),
                UNIQUE(id, organization_id, location_id, department_id),
                FOREIGN KEY(organization_id) REFERENCES organizations(id) ON DELETE RESTRICT,
                FOREIGN KEY(location_id, organization_id)
                    REFERENCES locations(id, organization_id) ON DELETE RESTRICT,
                FOREIGN KEY(department_id, organization_id, location_id)
                    REFERENCES departments(id, organization_id, location_id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS roles (
                id TEXT PRIMARY KEY,
                role_key TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL,
                scope_type TEXT NOT NULL
                    CHECK(scope_type IN ('platform','organization','location','department')),
                is_system INTEGER NOT NULL DEFAULT 1 CHECK(is_system IN (0,1)),
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_roles (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                role_id TEXT NOT NULL,
                organization_id TEXT,
                location_id TEXT,
                department_id TEXT,
                assigned_by TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(user_id, role_id, organization_id, location_id, department_id),
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY(role_id) REFERENCES roles(id) ON DELETE RESTRICT,
                FOREIGN KEY(organization_id) REFERENCES organizations(id) ON DELETE RESTRICT,
                FOREIGN KEY(location_id, organization_id)
                    REFERENCES locations(id, organization_id) ON DELETE RESTRICT,
                FOREIGN KEY(department_id, organization_id, location_id)
                    REFERENCES departments(id, organization_id, location_id) ON DELETE RESTRICT,
                FOREIGN KEY(assigned_by) REFERENCES users(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS legacy_identity_links (
                id TEXT PRIMARY KEY,
                legacy_tenant_id TEXT NOT NULL,
                legacy_user_id TEXT NOT NULL,
                legacy_token_version INTEGER NOT NULL CHECK(legacy_token_version >= 0),
                rbac_user_id TEXT NOT NULL UNIQUE,
                role_key TEXT NOT NULL CHECK(role_key IN
                    ('organization_admin','location_manager','client_worker')),
                organization_id TEXT NOT NULL,
                location_id TEXT,
                department_id TEXT,
                linked_by TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(legacy_tenant_id, legacy_user_id),
                FOREIGN KEY(rbac_user_id) REFERENCES users(id) ON DELETE RESTRICT,
                FOREIGN KEY(organization_id) REFERENCES organizations(id) ON DELETE RESTRICT,
                FOREIGN KEY(location_id, organization_id)
                    REFERENCES locations(id, organization_id) ON DELETE RESTRICT,
                FOREIGN KEY(department_id, organization_id, location_id)
                    REFERENCES departments(id, organization_id, location_id) ON DELETE RESTRICT,
                FOREIGN KEY(linked_by) REFERENCES users(id) ON DELETE RESTRICT
            );
            CREATE INDEX IF NOT EXISTS idx_legacy_identity_links_rbac_user
                ON legacy_identity_links(rbac_user_id);

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor_user_id TEXT,
                event_type TEXT NOT NULL CHECK(length(event_type) BETWEEN 1 AND 100),
                action TEXT NOT NULL CHECK(length(action) BETWEEN 1 AND 120),
                resource_type TEXT NOT NULL CHECK(length(resource_type) BETWEEN 1 AND 100),
                resource_id TEXT,
                outcome TEXT NOT NULL DEFAULT 'success'
                    CHECK(outcome IN ('success','denied','failure','pending')),
                organization_id TEXT,
                location_id TEXT,
                department_id TEXT,
                details_json TEXT NOT NULL DEFAULT '{}',
                ip_address TEXT,
                user_agent TEXT,
                request_id TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(actor_user_id) REFERENCES users(id) ON DELETE SET NULL,
                FOREIGN KEY(organization_id) REFERENCES organizations(id) ON DELETE SET NULL,
                FOREIGN KEY(location_id, organization_id)
                    REFERENCES locations(id, organization_id) ON DELETE SET NULL,
                FOREIGN KEY(department_id, organization_id, location_id)
                    REFERENCES departments(id, organization_id, location_id) ON DELETE SET NULL
            );

            CREATE INDEX IF NOT EXISTS idx_locations_org_status
                ON locations(organization_id, status);
            CREATE INDEX IF NOT EXISTS idx_departments_location_status
                ON departments(location_id, status);
            CREATE INDEX IF NOT EXISTS idx_users_scope_status
                ON users(organization_id, location_id, department_id, status);
            CREATE INDEX IF NOT EXISTS idx_user_roles_user
                ON user_roles(user_id, role_id);
            -- SQLite UNIQUE treats NULL values as distinct. Normalize nullable scope
            -- columns so the same role cannot be assigned twice to the same scope.
            CREATE UNIQUE INDEX IF NOT EXISTS idx_user_roles_scope_unique
                ON user_roles(
                    user_id,
                    role_id,
                    COALESCE(organization_id, ''),
                    COALESCE(location_id, ''),
                    COALESCE(department_id, '')
                );
            CREATE INDEX IF NOT EXISTS idx_audit_created
                ON audit_logs(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_audit_actor
                ON audit_logs(actor_user_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_audit_scope
                ON audit_logs(organization_id, location_id, department_id, created_at DESC);

            CREATE TRIGGER IF NOT EXISTS user_roles_scope_insert
            BEFORE INSERT ON user_roles
            BEGIN
                SELECT CASE
                    WHEN (SELECT scope_type FROM roles WHERE id=NEW.role_id)='platform'
                         AND (NEW.organization_id IS NOT NULL OR NEW.location_id IS NOT NULL OR NEW.department_id IS NOT NULL)
                    THEN RAISE(ABORT, 'platform role cannot have tenant scope')
                    WHEN (SELECT scope_type FROM roles WHERE id=NEW.role_id)='organization'
                         AND (NEW.organization_id IS NULL OR NEW.location_id IS NOT NULL OR NEW.department_id IS NOT NULL)
                    THEN RAISE(ABORT, 'organization role requires organization-only scope')
                    WHEN (SELECT scope_type FROM roles WHERE id=NEW.role_id)='location'
                         AND (NEW.organization_id IS NULL OR NEW.location_id IS NULL OR NEW.department_id IS NOT NULL)
                    THEN RAISE(ABORT, 'location role requires organization and location scope')
                    WHEN (SELECT scope_type FROM roles WHERE id=NEW.role_id)='department'
                         AND (NEW.organization_id IS NULL OR NEW.location_id IS NULL OR NEW.department_id IS NULL)
                    THEN RAISE(ABORT, 'department role requires full department scope')
                END;
                SELECT CASE WHEN NOT EXISTS (
                    SELECT 1 FROM users u WHERE u.id=NEW.user_id
                    AND u.organization_id IS NEW.organization_id
                    AND u.location_id IS NEW.location_id
                    AND u.department_id IS NEW.department_id
                ) THEN RAISE(ABORT, 'role scope must match user scope') END;
            END;

            CREATE TRIGGER IF NOT EXISTS user_roles_scope_update
            BEFORE UPDATE ON user_roles
            BEGIN
                SELECT RAISE(ABORT, 'user role assignments are immutable; revoke and reassign');
            END;

            CREATE TRIGGER IF NOT EXISTS audit_logs_no_update
            BEFORE UPDATE ON audit_logs BEGIN
                SELECT RAISE(ABORT, 'audit logs are append-only');
            END;
            CREATE TRIGGER IF NOT EXISTS audit_logs_no_delete
            BEFORE DELETE ON audit_logs BEGIN
                SELECT RAISE(ABORT, 'audit logs are append-only');
            END;
            """
        )
        user_columns = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "token_version" not in user_columns:
            conn.execute("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0")
        stamp = utc_now()
        for role_key, display_name, scope_type in ROLE_DEFINITIONS:
            conn.execute(
                """INSERT OR IGNORE INTO roles(id,role_key,display_name,scope_type,is_system,created_at)
                   VALUES(?,?,?,?,1,?)""",
                (uuid.uuid5(uuid.NAMESPACE_URL, f"mintora:role:{role_key}").hex,
                 role_key, display_name, scope_type, stamp),
            )
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass


def record_audit(
    path: str, *, event_type: str, action: str, resource_type: str,
    resource_id: str | None = None, actor_user_id: str | None = None,
    outcome: str = "success", organization_id: str | None = None,
    location_id: str | None = None, department_id: str | None = None,
    details: dict | None = None, ip_address: str | None = None,
    user_agent: str | None = None, request_id: str | None = None,
) -> int:
    if outcome not in {"success", "denied", "failure", "pending"}:
        raise ValueError("Invalid audit outcome")
    payload = json.dumps(details or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(payload.encode("utf-8")) > 16_384:
        raise ValueError("Audit details exceed 16 KiB")
    with connect(path) as conn:
        cursor = conn.execute(
            """INSERT INTO audit_logs
               (actor_user_id,event_type,action,resource_type,resource_id,outcome,
                organization_id,location_id,department_id,details_json,ip_address,
                user_agent,request_id,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (actor_user_id, event_type[:100], action[:120], resource_type[:100],
             resource_id, outcome, organization_id, location_id, department_id,
             payload, (ip_address or "")[:64] or None, (user_agent or "")[:512] or None,
             (request_id or "")[:128] or None, utc_now()),
        )
        return int(cursor.lastrowid)


def create_organization(path: str, name: str, slug: str) -> str:
    clean_name, clean_slug = str(name or "").strip(), str(slug or "").strip().lower()
    if not 2 <= len(clean_name) <= 160 or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}", clean_slug):
        raise ValueError("Organization name or slug is invalid")
    org_id, stamp = uuid.uuid4().hex, utc_now()
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO organizations(id,name,slug,created_at,updated_at) VALUES(?,?,?,?,?)",
            (org_id, clean_name, clean_slug, stamp, stamp),
        )
    return org_id


def create_location(path: str, organization_id: str, name: str, slug: str) -> str:
    clean_name, clean_slug = str(name or "").strip(), str(slug or "").strip().lower()
    if not 2 <= len(clean_name) <= 160 or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}", clean_slug):
        raise ValueError("Location name or slug is invalid")
    location_id, stamp = uuid.uuid4().hex, utc_now()
    with connect(path) as conn:
        conn.execute(
            """INSERT INTO locations(id,organization_id,name,slug,created_at,updated_at)
               VALUES(?,?,?,?,?,?)""",
            (location_id, organization_id, clean_name, clean_slug, stamp, stamp),
        )
    return location_id


def create_department(path: str, organization_id: str, location_id: str, name: str, slug: str) -> str:
    clean_name, clean_slug = str(name or "").strip(), str(slug or "").strip().lower()
    if not 2 <= len(clean_name) <= 160 or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}", clean_slug):
        raise ValueError("Department name or slug is invalid")
    department_id, stamp = uuid.uuid4().hex, utc_now()
    with connect(path) as conn:
        conn.execute(
            """INSERT INTO departments(id,organization_id,location_id,name,slug,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)""",
            (department_id, organization_id, location_id, clean_name, clean_slug, stamp, stamp),
        )
    return department_id


def create_pending_user(
    path: str, email: str, display_name: str, password: str, *,
    organization_id: str | None = None, location_id: str | None = None,
    department_id: str | None = None,
) -> str:
    clean_email = str(email or "").strip().lower()
    clean_name, clean_password = str(display_name or "").strip(), str(password or "")
    if not EMAIL_RE.fullmatch(clean_email):
        raise ValueError("A valid email address is required")
    if not 1 <= len(clean_name) <= 160:
        raise ValueError("Display name must contain 1 to 160 characters")
    if not PASSWORD_MIN_LENGTH <= len(clean_password) <= 256:
        raise ValueError("Password must contain 16 to 256 characters")
    user_id, stamp = uuid.uuid4().hex, utc_now()
    with connect(path) as conn:
        conn.execute(
            """INSERT INTO users
               (id,email,display_name,password_hash,status,organization_id,location_id,department_id,created_at,updated_at)
               VALUES(?,?,?,?, 'pending',?,?,?,?,?)""",
            (user_id, clean_email, clean_name, generate_password_hash(clean_password),
             organization_id, location_id, department_id, stamp, stamp),
        )
        conn.execute(
            """INSERT INTO audit_logs(event_type,action,resource_type,resource_id,outcome,
               organization_id,location_id,department_id,created_at)
               VALUES('account','registration_pending','user',?,'pending',?,?,?,?)""",
            (user_id, organization_id, location_id, department_id, stamp),
        )
    return user_id


def assign_role(
    path: str, user_id: str, role_key: str, *,
    organization_id: str | None = None, location_id: str | None = None,
    department_id: str | None = None, assigned_by: str | None = None,
) -> str:
    with connect(path) as conn:
        role = conn.execute("SELECT id,scope_type FROM roles WHERE role_key=?", (role_key,)).fetchone()
        user = conn.execute(
            """SELECT organization_id,location_id,department_id FROM users WHERE id=?""",
            (user_id,),
        ).fetchone()
        if not role or not user:
            raise ValueError("User or role does not exist")
        supplied = (organization_id, location_id, department_id)
        expected = tuple(user[key] for key in ("organization_id", "location_id", "department_id"))
        if supplied != expected:
            raise ValueError("Role scope must exactly match the user's assigned scope")
        role_id = uuid.uuid4().hex
        stamp = utc_now()
        conn.execute(
            """INSERT INTO user_roles
               (id,user_id,role_id,organization_id,location_id,department_id,assigned_by,created_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (role_id, user_id, role["id"], *supplied, assigned_by, stamp),
        )
        conn.execute(
            """INSERT INTO audit_logs
               (actor_user_id,event_type,action,resource_type,resource_id,outcome,
                organization_id,location_id,department_id,created_at)
               VALUES(?,'authorization','role_assigned','user',?,'success',?,?,?,?)""",
            (assigned_by, user_id, *supplied, stamp),
        )
        return role_id


def seed_superadmin(path: str, email: str, display_name: str, password: str) -> str:
    """Create the first platform account; never installs a default credential."""
    clean_email = str(email or "").strip().lower()
    clean_name, clean_password = str(display_name or "").strip(), str(password or "")
    if not EMAIL_RE.fullmatch(clean_email):
        raise ValueError("A valid Super Admin email address is required")
    if not 1 <= len(clean_name) <= 160:
        raise ValueError("Display name must contain 1 to 160 characters")
    if not PASSWORD_MIN_LENGTH <= len(clean_password) <= 256:
        raise ValueError("Super Admin password must contain 16 to 256 characters")
    user_id, stamp = uuid.uuid4().hex, utc_now()
    role_id = uuid.uuid5(uuid.NAMESPACE_URL, "mintora:role:super_admin").hex
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM user_roles ur JOIN roles r ON r.id=ur.role_id WHERE r.role_key='super_admin' LIMIT 1").fetchone():
            raise ValueError("A Super Admin already exists; bootstrap is one-time only")
        conn.execute(
            """INSERT INTO users
               (id,email,display_name,password_hash,status,created_at,updated_at)
               VALUES(?,?,?,?, 'active',?,?)""",
            (user_id, clean_email, clean_name, generate_password_hash(clean_password), stamp, stamp),
        )
        conn.execute(
            """INSERT INTO user_roles(id,user_id,role_id,created_at)
               VALUES(?,?,?,?)""",
            (uuid.uuid4().hex, user_id, role_id, stamp),
        )
        conn.execute(
            """INSERT INTO audit_logs(actor_user_id,event_type,action,resource_type,resource_id,
               outcome,details_json,created_at)
               VALUES(?,'bootstrap','super_admin_seeded','user',?,'success','{}',?)""",
            (user_id, user_id, stamp),
        )
    return user_id
