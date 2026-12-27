"""Scoped registration, organization-aware authentication and password recovery."""
from __future__ import annotations

import hashlib
import json
import hmac
import os
import re
import secrets
import smtplib
import sqlite3
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from flask import Blueprint, current_app, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

import mintora_rbac as rbac
from platform_admin_store import (
    authenticate_platform_admin, validate_platform_admin_session,
    set_platform_admin_password,
)

auth_v2 = Blueprint("mintora_auth_v2", __name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime | None = None) -> str:
    return (value or _now()).isoformat(timespec="seconds")


def _db_path() -> str:
    return str(current_app.config["MINTORA_RBAC_DB_PATH"])


def _normalize_place(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or ""))
    return " ".join(normalized.split()).casefold()


def _hash_key(value: str) -> str:
    key = str(current_app.config["SECRET_KEY"]).encode("utf-8")
    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()


def _sync_platform_admin_identity() -> None:
    """Mirror the existing Platform Admin identity into RBAC without creating a second account."""
    admin_path = str(current_app.config["PLATFORM_ADMIN_DB_PATH"])
    with sqlite3.connect(admin_path) as admin_conn:
        admin_conn.row_factory = sqlite3.Row
        admins = admin_conn.execute(
            """SELECT id,username,password_hash,status,token_version
               FROM platform_admins WHERE role='superadmin'"""
        ).fetchall()
    role_id = uuid.uuid5(uuid.NAMESPACE_URL, "mintora:role:super_admin").hex
    with rbac.connect(_db_path()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for admin in admins:
            existing = conn.execute(
                "SELECT id FROM users WHERE id=? OR email=? COLLATE NOCASE",
                (admin["id"], admin["username"]),
            ).fetchone()
            if existing and existing["id"] != admin["id"]:
                current_app.logger.error(
                    "Platform Admin identity email conflicts with a separate RBAC user; sync skipped."
                )
                continue
            stamp = _stamp()
            conn.execute(
                """INSERT INTO users
                   (id,email,display_name,password_hash,token_version,status,
                    created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                     email=excluded.email,display_name=excluded.display_name,
                     password_hash=excluded.password_hash,
                     token_version=excluded.token_version,status=excluded.status,
                     updated_at=excluded.updated_at""",
                (admin["id"], admin["username"], admin["username"],
                 admin["password_hash"], admin["token_version"],
                 "active" if admin["status"] == "active" else "disabled", stamp, stamp),
            )
            conn.execute(
                """INSERT OR IGNORE INTO user_roles
                   (id,user_id,role_id,created_at) VALUES(?,?,?,?)""",
                (uuid.uuid5(uuid.NAMESPACE_URL, f"mintora:platform-admin:{admin['id']}").hex,
                 admin["id"], role_id, stamp),
            )


def _init_auth_tables() -> None:
    path = _db_path()
    rbac.init_rbac_db(path)
    with rbac.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS organization_name_keys (
                normalized_name TEXT PRIMARY KEY,
                organization_id TEXT NOT NULL UNIQUE
                    REFERENCES organizations(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS password_reset_tokens (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at TEXT NOT NULL,
                consumed_at TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_password_reset_user
                ON password_reset_tokens(user_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS auth_rate_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action TEXT NOT NULL,
                key_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_auth_rate_events
                ON auth_rate_events(action, key_hash, created_at);
            """
        )
        # Rebuild normalized aliases without exposing or changing organization IDs.
        for row in conn.execute("SELECT id,name FROM organizations").fetchall():
            normalized = _normalize_place(row["name"])
            if normalized:
                conn.execute(
                    """INSERT OR IGNORE INTO organization_name_keys
                       (normalized_name,organization_id,created_at) VALUES(?,?,?)""",
                    (normalized, row["id"], _stamp()),
                )


def _rate_limited(action: str, keys: list[str], *, limit: int, window_seconds: int) -> bool:
    path = _db_path()
    now = _now()
    cutoff = _stamp(now - timedelta(seconds=window_seconds))
    hashes = {_hash_key(f"{action}:{key}") for key in keys if key}
    if not hashes:
        hashes = {_hash_key(f"{action}:unknown")}
    with rbac.connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM auth_rate_events WHERE created_at < ?", (_stamp(now - timedelta(days=2)),))
        placeholders = ",".join("?" for _ in hashes)
        counts = conn.execute(
            f"""SELECT key_hash,COUNT(*) AS total FROM auth_rate_events
                WHERE action=? AND key_hash IN ({placeholders}) AND created_at>=?
                GROUP BY key_hash""",
            (action, *sorted(hashes), cutoff),
        ).fetchall()
        if any(int(row["total"]) >= limit for row in counts):
            return True
        conn.executemany(
            "INSERT INTO auth_rate_events(action,key_hash,created_at) VALUES(?,?,?)",
            [(action, item, _stamp(now)) for item in sorted(hashes)],
        )
    return False


def _audit(action: str, outcome: str, *, user_id: str | None = None,
           organization_id: str | None = None, details: dict | None = None) -> None:
    try:
        rbac.record_audit(
            _db_path(), event_type="authentication", action=action,
            resource_type="user" if user_id else "session", resource_id=user_id,
            actor_user_id=user_id, outcome=outcome, organization_id=organization_id,
            details=details or {}, ip_address=request.remote_addr,
            user_agent=request.headers.get("User-Agent", "")[:512],
            request_id=request.headers.get("X-Request-ID", ""),
        )
    except (sqlite3.Error, ValueError):
        current_app.logger.exception("RBAC authentication audit write failed")


def _resolve_or_create_org(place_name: str) -> str:
    normalized = _normalize_place(place_name)
    if not 2 <= len(normalized) <= 160:
        raise ValueError("اسم المكان مطلوب ويجب أن يكون بين 2 و160 حرفاً.")
    path = _db_path()
    with rbac.connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT organization_id FROM organization_name_keys
               WHERE normalized_name=?""", (normalized,),
        ).fetchone()
        if row:
            return str(row["organization_id"])
        org_id = uuid.uuid4().hex
        stamp = _stamp()
        slug = "org-" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]
        conn.execute(
            """INSERT INTO organizations(id,name,slug,status,created_at,updated_at)
               VALUES(?,?,?,'active',?,?)""",
            (org_id, " ".join(str(place_name).split()), slug, stamp, stamp),
        )
        conn.execute(
            """INSERT INTO organization_name_keys(normalized_name,organization_id,created_at)
               VALUES(?,?,?)""", (normalized, org_id, stamp),
        )
        return org_id


def register_pending_user(*, email: str, display_name: str, password: str,
                          place_name: str) -> str:
    organization_id = _resolve_or_create_org(place_name)
    user_id = rbac.create_pending_user(
        _db_path(), email, display_name, password, organization_id=organization_id,
    )
    _audit("registration_pending", "pending", user_id=user_id,
           organization_id=organization_id)
    return user_id


def authenticate_scoped_user(email: str, password: str, place_name: str) -> dict | None:
    clean_email = str(email or "").strip().lower()
    normalized = _normalize_place(place_name)
    with rbac.connect(_db_path()) as conn:
        row = conn.execute(
            """SELECT u.id,u.email,u.display_name,u.password_hash,u.status,
                      u.organization_id,u.location_id,u.department_id,u.token_version,
                      o.name AS organization_name,o.status AS organization_status,
                      r.role_key
               FROM users u
               JOIN organizations o ON o.id=u.organization_id
               LEFT JOIN user_roles ur ON ur.user_id=u.id
               LEFT JOIN roles r ON r.id=ur.role_id
               JOIN organization_name_keys nk ON nk.organization_id=o.id
               WHERE u.email=? COLLATE NOCASE AND nk.normalized_name=?
               ORDER BY CASE WHEN r.role_key IS NULL THEN 1 ELSE 0 END LIMIT 1""",
            (clean_email, normalized),
        ).fetchone()
    if not row:
        _audit("login_failed", "failure", details={"reason": "invalid_credentials"})
        return None
    if not check_password_hash(row["password_hash"], str(password or "")):
        _audit("login_failed", "failure", user_id=row["id"],
               organization_id=row["organization_id"],
               details={"reason": "invalid_credentials"})
        return None
    if row["status"] != "active" or row["organization_status"] != "active" or not row["role_key"]:
        _audit("login_denied", "denied", user_id=row["id"],
               organization_id=row["organization_id"],
               details={"reason": "account_pending_or_inactive"})
        return {"pending": True}
    result = dict(row)
    result.pop("password_hash", None)
    result["pending"] = False
    _audit("login_succeeded", "success", user_id=row["id"],
           organization_id=row["organization_id"])
    return result


def validate_scoped_session(user_id: str, organization_id: str | None, token_version: int) -> bool:
    with rbac.connect(_db_path()) as conn:
        if organization_id:
            row = conn.execute(
                """SELECT 1 FROM users u JOIN organizations o ON o.id=u.organization_id
                   WHERE u.id=? AND u.organization_id=? AND u.token_version=?
                     AND u.status='active' AND o.status='active'
                     AND EXISTS(SELECT 1 FROM user_roles ur WHERE ur.user_id=u.id)""",
                (user_id, organization_id, int(token_version)),
            ).fetchone()
        else:
            # The single Platform/Super Admin identity is intentionally platform-scoped
            # and has no organization row. Validate its exact null-scope role assignment.
            row = conn.execute(
                """SELECT 1 FROM users u
                   WHERE u.id=? AND u.organization_id IS NULL AND u.location_id IS NULL
                     AND u.department_id IS NULL AND u.token_version=? AND u.status='active'
                     AND EXISTS(
                       SELECT 1 FROM user_roles ur JOIN roles r ON r.id=ur.role_id
                       WHERE ur.user_id=u.id AND r.role_key='super_admin'
                         AND ur.organization_id IS NULL AND ur.location_id IS NULL
                         AND ur.department_id IS NULL
                     )""",
                (user_id, int(token_version)),
            ).fetchone()
    return row is not None


def _send_reset_email(email: str, token: str) -> bool:
    host = os.environ.get("MINTORA_SMTP_HOST", "").strip()
    sender = os.environ.get("MINTORA_SMTP_FROM", "").strip()
    if not host or not sender:
        current_app.logger.error("Password reset email is not configured; SMTP host/from are required.")
        return False
    port = int(os.environ.get("MINTORA_SMTP_PORT", "587"))
    username = os.environ.get("MINTORA_SMTP_USERNAME", "")
    password = os.environ.get("MINTORA_SMTP_PASSWORD", "")
    use_tls = os.environ.get("MINTORA_SMTP_STARTTLS", "1").strip().lower() not in {"0", "false", "no"}
    base_url = current_app.config.get("MINTORA_PUBLIC_BASE_URL", "").rstrip("/")
    reset_url = f"{base_url}/#reset_token={token}"
    message = EmailMessage()
    message["Subject"] = "Mintora password reset"
    message["From"] = sender
    message["To"] = email
    message.set_content(
        "A password reset was requested for your Mintora account.\n"
        f"Use this one-time link within 20 minutes: {reset_url}\n"
        "If you did not request this, ignore this message."
    )
    try:
        with smtplib.SMTP(host, port, timeout=10) as server:
            if use_tls:
                server.starttls()
            if username:
                server.login(username, password)
            server.send_message(message)
        return True
    except (OSError, smtplib.SMTPException):
        current_app.logger.exception("Password reset email delivery failed.")
        return False


def request_password_reset(email: str, place_name: str, ip_address: str) -> None:
    clean_email = str(email or "").strip().lower()
    normalized = _normalize_place(place_name)
    if _rate_limited("forgot_password", [clean_email, ip_address], limit=5, window_seconds=3600):
        _audit("password_reset_rate_limited", "denied")
        return
    with rbac.connect(_db_path()) as conn:
        if normalized:
            user = conn.execute(
                """SELECT u.id,u.email,u.organization_id FROM users u
                   JOIN organization_name_keys nk ON nk.organization_id=u.organization_id
                   JOIN organizations o ON o.id=u.organization_id
                   WHERE u.email=? COLLATE NOCASE AND nk.normalized_name=?
                     AND u.status IN ('active','pending') AND o.status='active'""",
                (clean_email, normalized),
            ).fetchone()
        else:
            user = conn.execute(
                """SELECT u.id,u.email,u.organization_id FROM users u
                   JOIN user_roles ur ON ur.user_id=u.id
                   JOIN roles r ON r.id=ur.role_id
                   WHERE u.email=? COLLATE NOCASE AND r.role_key='super_admin'
                     AND u.status='active'""",
                (clean_email,),
            ).fetchone()
        if not user:
            _audit("password_reset_requested", "pending",
                   details={"result": "not_eligible"})
            return
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        now = _now()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """INSERT INTO password_reset_tokens(token_hash,user_id,expires_at,created_at)
               VALUES(?,?,?,?)""",
            (token_hash, user["id"], _stamp(now + timedelta(minutes=20)), _stamp(now)),
        )
    _audit("password_reset_requested", "pending", user_id=user["id"],
           organization_id=user["organization_id"])
    if not _send_reset_email(user["email"], raw_token):
        _audit("password_reset_delivery_failed", "failure", user_id=user["id"],
               organization_id=user["organization_id"])


def consume_password_reset(token: str, new_password: str) -> bool:
    password = str(new_password or "")
    if not 16 <= len(password) <= 256:
        raise ValueError("كلمة المرور يجب أن تكون من 16 إلى 256 حرفاً.")
    raw_token = str(token or "")
    if not 32 <= len(raw_token) <= 256:
        return False
    if _rate_limited("reset_password", [request.remote_addr or "unknown",
                                        hashlib.sha256(raw_token.encode()).hexdigest()],
                     limit=10, window_seconds=3600):
        return False
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now = _stamp()
    with rbac.connect(_db_path()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT t.user_id,u.organization_id FROM password_reset_tokens t
               JOIN users u ON u.id=t.user_id
               WHERE t.token_hash=? AND t.consumed_at IS NULL
                 AND t.expires_at>? AND u.status IN ('active','pending')""",
            (token_hash, now),
        ).fetchone()
        if not row:
            return False
        with sqlite3.connect(current_app.config["PLATFORM_ADMIN_DB_PATH"]) as admin_conn:
            admin_conn.row_factory = sqlite3.Row
            platform_admin = admin_conn.execute(
                "SELECT username FROM platform_admins WHERE id=? AND status='active'",
                (row["user_id"],),
            ).fetchone()
        if platform_admin and not set_platform_admin_password(
            current_app.config["PLATFORM_ADMIN_DB_PATH"], platform_admin["username"], password
        ):
            return False
        conn.execute(
            """UPDATE users SET password_hash=?,token_version=token_version+1,updated_at=?
               WHERE id=?""",
            (generate_password_hash(password), now, row["user_id"]),
        )
        conn.execute(
            "UPDATE password_reset_tokens SET consumed_at=? WHERE token_hash=?",
            (now, token_hash),
        )
        conn.execute(
            """UPDATE password_reset_tokens SET consumed_at=?
               WHERE user_id=? AND consumed_at IS NULL""",
            (now, row["user_id"]),
        )
        conn.execute(
            """INSERT INTO audit_logs(actor_user_id,event_type,action,resource_type,
               resource_id,outcome,organization_id,details_json,created_at)
               VALUES(?,'authentication','password_reset_completed','user',?,'success',?,'{}',?)""",
            (row["user_id"], row["user_id"], row["organization_id"], now),
        )
    return True


def approve_pending_user(user_id: str, *, role_key: str, organization_id: str,
                         location_id: str | None, department_id: str | None,
                         actor_admin_id: str) -> None:
    if role_key not in {"organization_admin", "location_manager", "client_worker"}:
        raise ValueError("الدور المطلوب غير مسموح به.")
    if role_key == "organization_admin" and (location_id or department_id):
        raise ValueError("مدير المؤسسة لا يحتاج نطاق فرع أو قسم.")
    if role_key == "location_manager" and (not location_id or department_id):
        raise ValueError("مدير الفرع يحتاج فرعاً واحداً فقط.")
    if role_key == "client_worker" and (not location_id or not department_id):
        raise ValueError("العامل يحتاج فرعاً وقسماً محددين.")
    stamp = _stamp()
    with rbac.connect(_db_path()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        user = conn.execute(
            "SELECT organization_id,status FROM users WHERE id=?", (user_id,)
        ).fetchone()
        if not user or user["status"] != "pending" or user["organization_id"] != organization_id:
            raise ValueError("الحساب غير موجود أو لم يعد في حالة انتظار داخل المؤسسة المحددة.")
        if location_id:
            location = conn.execute(
                "SELECT 1 FROM locations WHERE id=? AND organization_id=? AND status='active'",
                (location_id, organization_id),
            ).fetchone()
            if not location:
                raise ValueError("الفرع غير تابع للمؤسسة أو غير نشط.")
        if department_id:
            department = conn.execute(
                """SELECT 1 FROM departments WHERE id=? AND organization_id=?
                   AND location_id=? AND status='active'""",
                (department_id, organization_id, location_id),
            ).fetchone()
            if not department:
                raise ValueError("القسم غير تابع للفرع والمؤسسة المحددين.")
        conn.execute(
            """UPDATE users SET location_id=?,department_id=?,status='active',
               token_version=token_version+1,updated_at=? WHERE id=?""",
            (location_id, department_id, stamp, user_id),
        )
        role = conn.execute("SELECT id FROM roles WHERE role_key=?", (role_key,)).fetchone()
        conn.execute(
            """INSERT INTO user_roles(id,user_id,role_id,organization_id,location_id,
               department_id,created_at) VALUES(?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex, user_id, role["id"], organization_id,
             location_id, department_id, stamp),
        )
        conn.execute(
            "UPDATE organizations SET status='active',updated_at=? WHERE id=?",
            (stamp, organization_id),
        )
        conn.execute(
            """INSERT INTO audit_logs(actor_user_id,event_type,action,resource_type,
               resource_id,outcome,organization_id,location_id,department_id,details_json,created_at)
               VALUES(?,'authorization','user_approved','user',?,'success',?,?,?,?,?)""",
            (actor_admin_id, user_id, organization_id, location_id, department_id,
             '{"role":"' + role_key + '","approved_by":"' + actor_admin_id + '"}', stamp),
        )


def _platform_admin() -> bool:
    admin_id = session.get("platform_admin_id")
    return bool(
        session.get("mintora_authenticated")
        and session.get("tenant_id") == "legacy"
        and session.get("tenant_role") == "superadmin"
        and admin_id
        and validate_platform_admin_session(
            current_app.config["PLATFORM_ADMIN_DB_PATH"], admin_id,
            session.get("platform_admin_token_version", -1),
        )
    )


@auth_v2.before_request
def _auth_v2_rate_limit_guard():
    if request.path.endswith("/login"):
        data = request.get_json(silent=True) or {}
        email = str(data.get("email") or data.get("username") or "").strip().lower()
        if _rate_limited("login_v2", [email, request.remote_addr or "unknown"],
                         limit=10, window_seconds=900):
            _audit("login_rate_limited", "denied")
            return jsonify(error="تعذر تسجيل الدخول حالياً. حاول لاحقاً.", code="rate_limited"), 429


@auth_v2.post("/api/v2/auth/register")
def register():
    data = request.get_json(silent=True) or {}
    try:
        user_id = register_pending_user(
            email=data.get("email"), display_name=data.get("display_name"),
            password=data.get("password"), place_name=data.get("place_name"),
        )
    except sqlite3.IntegrityError:
        return jsonify(message="إذا كانت البيانات صالحة فسيتم إرسالها للمراجعة.", status="pending"), 202
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    return jsonify(ok=True, status="pending", user_id=user_id,
                   message="تم استلام طلب التسجيل وسيظل معلقاً حتى اعتماده."), 202


@auth_v2.post("/api/v2/auth/login")
def login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "")
    place_name = str(data.get("place_name") or "")
    if not email or not password:
        _audit("login_failed", "failure", details={"reason": "missing_credentials"})
        return jsonify(error="بيانات الدخول غير صحيحة.", code="invalid_credentials"), 401
    platform_admin = authenticate_platform_admin(
        current_app.config["PLATFORM_ADMIN_DB_PATH"], email, password
    )
    if platform_admin:
        _sync_platform_admin_identity()
        session.clear()
        session.permanent = True
        session["mintora_authenticated"] = True
        session["mintora_rbac_authenticated"] = True
        session["mintora_rbac_user_id"] = platform_admin["id"]
        session["mintora_rbac_org_id"] = None
        session["mintora_rbac_token_version"] = platform_admin["token_version"]
        session["mintora_rbac_role"] = "super_admin"
        session["tenant_id"] = "legacy"
        session["tenant_role"] = "superadmin"
        session["tenant_email"] = platform_admin["username"]
        session["platform_admin_id"] = platform_admin["id"]
        session["platform_admin_token_version"] = platform_admin["token_version"]
        session["mintora_csrf"] = secrets.token_urlsafe(32)
        _audit("login_succeeded", "success", user_id=platform_admin["id"])
        response = jsonify(ok=True, authenticated=True, role="super_admin",
                           csrf_token=session["mintora_csrf"])
        response.headers["Cache-Control"] = "no-store"
        return response
    if not place_name:
        _audit("login_failed", "failure", details={"reason": "invalid_credentials"})
        return jsonify(error="بيانات الدخول غير صحيحة.", code="invalid_credentials"), 401
    account = authenticate_scoped_user(email, password, place_name)
    if not account:
        return jsonify(error="بيانات الدخول غير صحيحة.", code="invalid_credentials"), 401
    if account.get("pending"):
        return jsonify(error="الحساب قيد المراجعة ولم يتم اعتماده بعد.", code="account_pending"), 403
    session.clear()
    session.permanent = True
    session["mintora_authenticated"] = True
    session["mintora_rbac_authenticated"] = True
    session["mintora_rbac_user_id"] = account["id"]
    session["mintora_rbac_org_id"] = account["organization_id"]
    session["mintora_rbac_token_version"] = account["token_version"]
    session["mintora_rbac_role"] = account["role_key"]
    session["mintora_csrf"] = secrets.token_urlsafe(32)
    response = jsonify(ok=True, authenticated=True, role=account["role_key"],
                       organization_id=account["organization_id"],
                       organization_name=account["organization_name"],
                       csrf_token=session["mintora_csrf"])
    response.headers["Cache-Control"] = "no-store"
    return response


@auth_v2.get("/api/v2/auth/session")
def auth_session():
    if _platform_admin():
        response = jsonify(
            authenticated=True, role="super_admin",
            csrf_token=session.get("mintora_csrf"),
        )
        response.headers["Cache-Control"] = "no-store"
        return response
    user_id = session.get("mintora_rbac_user_id")
    org_id = session.get("mintora_rbac_org_id")
    valid = bool(
        session.get("mintora_rbac_authenticated") and user_id and org_id
        and validate_scoped_session(user_id, org_id,
                                    session.get("mintora_rbac_token_version", -1))
    )
    if not valid and session.get("mintora_rbac_authenticated"):
        session.clear()
    response = jsonify(
        authenticated=valid,
        role=session.get("mintora_rbac_role") if valid else None,
        organization_id=org_id if valid else None,
        csrf_token=session.get("mintora_csrf") if valid else None,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@auth_v2.post("/api/v2/auth/forgot-password")
def forgot_password():
    data = request.get_json(silent=True) or {}
    # The same generic response is returned for known, unknown and rate-limited accounts.
    request_password_reset(data.get("email"), data.get("place_name"),
                           request.remote_addr or "unknown")
    response = jsonify(message="إذا كانت البيانات مطابقة لحساب مسجل، فستصلك تعليمات الاستعادة.")
    response.headers["Cache-Control"] = "no-store"
    return response, 202


@auth_v2.post("/api/v2/auth/reset-password")
def reset_password():
    data = request.get_json(silent=True) or {}
    try:
        changed = consume_password_reset(data.get("token"), data.get("new_password"))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    if not changed:
        _audit("password_reset_failed", "failure",
               details={"reason": "invalid_or_expired_or_reused_token"})
        return jsonify(error="الرابط غير صالح أو منتهي الصلاحية أو سبق استخدامه.",
                       code="invalid_or_expired_token"), 400
    session.clear()
    response = jsonify(ok=True, authenticated=False, reauthentication_required=True)
    response.headers["Cache-Control"] = "no-store"
    return response


@auth_v2.post("/api/v2/auth/logout")
def logout():
    session.clear()
    response = jsonify(ok=True, authenticated=False)
    response.headers["Cache-Control"] = "no-store"
    return response


@auth_v2.get("/api/v2/admin/users")
def list_pending_users():
    if not _platform_admin():
        return jsonify(error="غير مصرح.", code="forbidden"), 403
    with rbac.connect(_db_path()) as conn:
        rows = conn.execute(
            """SELECT u.id,u.email,u.display_name,u.organization_id,
                      o.name AS organization_name,u.created_at
               FROM users u JOIN organizations o ON o.id=u.organization_id
               WHERE u.status='pending'
               ORDER BY u.created_at ASC LIMIT 500"""
        ).fetchall()
        users = []
        for row in rows:
            item = dict(row)
            item["locations"] = [
                dict(location) for location in conn.execute(
                    """SELECT id,name FROM locations
                       WHERE organization_id=? AND status='active' ORDER BY name""",
                    (item["organization_id"],),
                ).fetchall()
            ]
            item["departments"] = [
                dict(department) for department in conn.execute(
                    """SELECT id,location_id,name FROM departments
                       WHERE organization_id=? AND status='active' ORDER BY name""",
                    (item["organization_id"],),
                ).fetchall()
            ]
            users.append(item)
    return jsonify(users=users)


@auth_v2.post("/api/v2/admin/users/<user_id>/approve")
def approve_user(user_id: str):
    if not _platform_admin():
        return jsonify(error="غير مصرح.", code="forbidden"), 403
    data = request.get_json(silent=True) or {}
    try:
        approve_pending_user(
            user_id, role_key=str(data.get("role_key") or ""),
            organization_id=str(data.get("organization_id") or ""),
            location_id=data.get("location_id"),
            department_id=data.get("department_id"),
            actor_admin_id=session["platform_admin_id"],
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        return jsonify(error=str(exc)), 400
    return jsonify(ok=True, user_id=user_id, status="active")



def _user_management_allowed(principal: dict, target: dict | None = None) -> bool:
    """Authorize identity-management actions against the persisted target user's RBAC scope."""
    role = principal["role_key"]
    if role == "super_admin":
        return True
    if role == "client_worker":
        return False
    if not target or target.get("organization_id") != principal.get("organization_id"):
        return False
    if role == "organization_admin":
        return target.get("role_key") != "super_admin"
    return (
        role == "location_manager"
        and target.get("location_id") == principal.get("location_id")
        and target.get("role_key") == "client_worker"
    )


def _load_user_management_row(conn, user_id: str) -> dict | None:
    row = conn.execute(
        """SELECT u.id,u.email,u.display_name,u.status,u.organization_id,
                  u.location_id,u.department_id,u.created_at,r.role_key
           FROM users u LEFT JOIN user_roles ur ON ur.user_id=u.id
           LEFT JOIN roles r ON r.id=ur.role_id WHERE u.id=?""",
        (user_id,),
    ).fetchone()
    return dict(row) if row else None


@auth_v2.route("/api/v2/scoped/users", methods=["GET", "POST"])
def scoped_user_directory():
    """First migrated functional group: identity records authorized by stored RBAC ownership."""
    import json

    principal = _request_scoped_principal()
    if not principal:
        return jsonify(error="النطاق غير صالح.", code="scope_invalid"), 401

    if request.method == "GET":
        with rbac.connect(_db_path()) as conn:
            rows = conn.execute(
                """SELECT u.id,u.email,u.display_name,u.status,u.organization_id,
                          u.location_id,u.department_id,u.created_at,r.role_key
                   FROM users u LEFT JOIN user_roles ur ON ur.user_id=u.id
                   LEFT JOIN roles r ON r.id=ur.role_id
                   WHERE u.status IN ('pending','active','suspended','disabled')
                   ORDER BY u.created_at DESC LIMIT 1000"""
            ).fetchall()
            users = [dict(row) for row in rows]
        visible = [
            row for row in users
            if row["id"] == principal["id"] or _user_management_allowed(principal, row)
        ]
        rbac.record_audit(
            _db_path(), event_type="authorization", action="user_directory_read",
            resource_type="user_collection", actor_user_id=principal["id"],
            outcome="success", organization_id=principal.get("organization_id"),
            location_id=principal.get("location_id"), department_id=principal.get("department_id"),
            details={"returned_count": len(visible)},
            ip_address=request.remote_addr, request_id=request.headers.get("X-Request-ID", ""),
        )
        return jsonify(users=visible)

    data = request.get_json(silent=True) or {}
    role_key = str(data.get("role_key") or "")
    organization_id = str(data.get("organization_id") or principal.get("organization_id") or "")
    location_id = str(data.get("location_id") or "") or None
    department_id = str(data.get("department_id") or "") or None

    allowed_role = role_key in {"organization_admin", "location_manager", "client_worker"}
    allowed_creator = principal["role_key"] == "super_admin" or (
        principal["role_key"] == "organization_admin"
        and organization_id == principal["organization_id"]
    ) or (
        principal["role_key"] == "location_manager"
        and role_key == "client_worker"
        and organization_id == principal["organization_id"]
        and location_id == principal["location_id"]
    )
    if not allowed_role or not allowed_creator:
        rbac.record_audit(
            _db_path(), event_type="authorization", action="user_create_denied",
            resource_type="user", actor_user_id=principal["id"], outcome="denied",
            organization_id=principal.get("organization_id"),
            location_id=principal.get("location_id"), department_id=principal.get("department_id"),
            details={"requested_role": role_key, "requested_scope": {
                "organization_id": organization_id, "location_id": location_id,
                "department_id": department_id,
            }},
        )
        return jsonify(error="غير مصرح بإنشاء مستخدم في هذا النطاق.", code="scope_forbidden"), 403

    if role_key == "organization_admin" and (location_id or department_id):
        return jsonify(error="مدير المؤسسة يحتاج نطاق المؤسسة فقط.", code="invalid_scope"), 400
    if role_key == "location_manager" and (not location_id or department_id):
        return jsonify(error="مدير الفرع يحتاج فرعاً واحداً فقط.", code="invalid_scope"), 400
    if role_key == "client_worker" and (not location_id or not department_id):
        return jsonify(error="العامل يحتاج فرعاً وقسماً محددين.", code="invalid_scope"), 400
    try:
        user_id = rbac.create_pending_user(
            _db_path(), str(data.get("email") or ""),
            str(data.get("display_name") or ""), str(data.get("password") or ""),
            organization_id=organization_id,
        )
        approve_pending_user(
            user_id, role_key=role_key, organization_id=organization_id,
            location_id=location_id, department_id=department_id,
            actor_admin_id=principal["id"],
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        return jsonify(error=str(exc), code="user_create_invalid"), 400

    rbac.record_audit(
        _db_path(), event_type="account", action="scoped_user_created",
        resource_type="user", resource_id=user_id, actor_user_id=principal["id"],
        outcome="success", organization_id=organization_id,
        location_id=location_id, department_id=department_id,
        details={"role_key": role_key},
    )
    return jsonify(ok=True, user_id=user_id, role_key=role_key,
                   organization_id=organization_id, location_id=location_id,
                   department_id=department_id, status="active"), 201


@auth_v2.route("/api/v2/scoped/users/<user_id>", methods=["GET", "PATCH", "DELETE"])
def scoped_user_detail(user_id: str):
    principal = _request_scoped_principal()
    if not principal:
        return jsonify(error="النطاق غير صالح.", code="scope_invalid"), 401

    with rbac.connect(_db_path()) as conn:
        target = _load_user_management_row(conn, user_id)
        if not target:
            return jsonify(error="المستخدم غير موجود.", code="not_found"), 404
        is_self_read = request.method == "GET" and target["id"] == principal["id"]
        allowed = is_self_read or _user_management_allowed(principal, target)
        if not allowed:
            rbac.record_audit(
                _db_path(), event_type="authorization",
                action=f"user_{request.method.lower()}_denied",
                resource_type="user", resource_id=user_id,
                actor_user_id=principal["id"], outcome="denied",
                organization_id=principal.get("organization_id"),
                location_id=principal.get("location_id"),
                department_id=principal.get("department_id"),
                details={"target_scope": {
                    "organization_id": target["organization_id"],
                    "location_id": target["location_id"],
                    "department_id": target["department_id"],
                    "role_key": target["role_key"],
                }},
            )
            return jsonify(error="محاولة الوصول خارج النطاق المصرح به.", code="scope_forbidden"), 403

        if request.method == "GET":
            return jsonify(user=target)

        if target["id"] == principal["id"]:
            return jsonify(error="لا يمكن تعطيل حساب الجلسة الحالية.", code="self_change_forbidden"), 403

        new_status = "disabled" if request.method == "DELETE" else str(
            (request.get_json(silent=True) or {}).get("status") or ""
        )
        if new_status not in {"active", "suspended", "disabled"}:
            return jsonify(error="حالة المستخدم غير صالحة.", code="invalid_status"), 400

        stamp = _stamp()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE users SET status=?,token_version=token_version+1,updated_at=? WHERE id=?",
            (new_status, stamp, user_id),
        )
        conn.execute(
            """INSERT INTO audit_logs(actor_user_id,event_type,action,resource_type,
               resource_id,outcome,organization_id,location_id,department_id,details_json,created_at)
               VALUES(?,'authorization',?,'user',?,'success',?,?,?,?,?)""",
            (principal["id"], "user_disabled" if request.method == "DELETE" else "user_status_updated",
             user_id, target["organization_id"], target["location_id"],
             target["department_id"], json.dumps({"status": new_status}), stamp),
        )
    return jsonify(ok=True, user_id=user_id, status=new_status,
                   sessions_revoked=True, deleted=request.method == "DELETE")

def _legacy_registry_path() -> str | None:
    value = current_app.config.get("MINTORA_TENANT_REGISTRY_PATH")
    return str(value) if value else None


@auth_v2.get("/api/v2/admin/legacy-users")
def list_legacy_users_for_migration():
    """Platform-only inventory of old identities; never exposes password hashes."""
    if not _platform_admin():
        return jsonify(error="غير مصرح.", code="forbidden"), 403
    registry_path = _legacy_registry_path()
    if not registry_path:
        return jsonify(error="سجل الحسابات القديمة غير مهيأ.", code="legacy_registry_unavailable"), 503
    with sqlite3.connect(registry_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """SELECT u.id AS legacy_user_id,u.tenant_id AS legacy_tenant_id,
                      u.email,u.role AS legacy_role,u.status,u.token_version,
                      t.name AS tenant_name,t.status AS tenant_status
               FROM tenant_users u JOIN tenants t ON t.id=u.tenant_id
               ORDER BY t.name,u.email LIMIT 1000"""
        ).fetchall()
    with rbac.connect(_db_path()) as conn:
        links = {
            (row["legacy_tenant_id"], row["legacy_user_id"]): dict(row)
            for row in conn.execute(
                """SELECT legacy_tenant_id,legacy_user_id,rbac_user_id,role_key,
                          organization_id,location_id,department_id
                   FROM legacy_identity_links"""
            ).fetchall()
        }
    users = []
    for row in rows:
        item = dict(row)
        link = links.get((item["legacy_tenant_id"], item["legacy_user_id"]))
        item["migration"] = link or None
        item.pop("token_version", None)
        users.append(item)
    return jsonify(users=users)


@auth_v2.post("/api/v2/admin/legacy-users/<legacy_tenant_id>/<legacy_user_id>/migrate")
def migrate_legacy_user(legacy_tenant_id: str, legacy_user_id: str):
    """Copy one explicitly reviewed legacy identity into a chosen exact RBAC scope."""
    if not _platform_admin():
        return jsonify(error="غير مصرح.", code="forbidden"), 403
    if not (re.fullmatch(r"[a-f0-9]{32}", legacy_tenant_id)
            and re.fullmatch(r"[a-f0-9]{32}", legacy_user_id)):
        return jsonify(error="معرّف الحساب القديم غير صالح.", code="invalid_legacy_identity"), 400
    registry_path = _legacy_registry_path()
    if not registry_path:
        return jsonify(error="سجل الحسابات القديمة غير مهيأ.", code="legacy_registry_unavailable"), 503
    data = request.get_json(silent=True) or {}
    role_key = str(data.get("role_key") or "")
    organization_id = str(data.get("organization_id") or "")
    location_id = str(data.get("location_id") or "") or None
    department_id = str(data.get("department_id") or "") or None
    if role_key not in {"organization_admin", "location_manager", "client_worker"}:
        return jsonify(error="الدور غير مسموح لعملية الترحيل.", code="invalid_role"), 400
    if role_key == "organization_admin" and (location_id or department_id):
        return jsonify(error="مدير المؤسسة يحتاج نطاق المؤسسة فقط.", code="invalid_scope"), 400
    if role_key == "location_manager" and (not location_id or department_id):
        return jsonify(error="مدير الفرع يحتاج فرعاً واحداً فقط.", code="invalid_scope"), 400
    if role_key == "client_worker" and (not location_id or not department_id):
        return jsonify(error="العامل يحتاج فرعاً وقسماً محددين.", code="invalid_scope"), 400

    with sqlite3.connect(registry_path) as legacy_conn:
        legacy_conn.row_factory = sqlite3.Row
        legacy = legacy_conn.execute(
            """SELECT u.id,u.tenant_id,u.email,u.password_hash,u.role,u.status,
                      u.token_version,t.name AS tenant_name,t.status AS tenant_status
               FROM tenant_users u JOIN tenants t ON t.id=u.tenant_id
               WHERE u.id=? AND u.tenant_id=?""",
            (legacy_user_id, legacy_tenant_id),
        ).fetchone()
    if not legacy or legacy["status"] != "active" or legacy["tenant_status"] != "active":
        return jsonify(error="الحساب القديم غير موجود أو غير نشط.", code="legacy_user_unavailable"), 404

    stamp = _stamp()
    created = False
    with rbac.connect(_db_path()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        org = conn.execute(
            "SELECT name FROM organizations WHERE id=? AND status='active'",
            (organization_id,),
        ).fetchone()
        if not org:
            return jsonify(error="المؤسسة غير موجودة أو غير نشطة.", code="invalid_organization"), 400
        if location_id:
            location = conn.execute(
                "SELECT 1 FROM locations WHERE id=? AND organization_id=? AND status='active'",
                (location_id, organization_id),
            ).fetchone()
            if not location:
                return jsonify(error="الفرع لا يتبع المؤسسة المحددة أو غير نشط.", code="invalid_location"), 400
        if department_id:
            department = conn.execute(
                """SELECT 1 FROM departments WHERE id=? AND organization_id=?
                   AND location_id=? AND status='active'""",
                (department_id, organization_id, location_id),
            ).fetchone()
            if not department:
                return jsonify(error="القسم لا يتبع الفرع والمؤسسة المحددين أو غير نشط.", code="invalid_department"), 400

        existing_link = conn.execute(
            """SELECT * FROM legacy_identity_links
               WHERE legacy_tenant_id=? AND legacy_user_id=?""",
            (legacy_tenant_id, legacy_user_id),
        ).fetchone()
        if existing_link:
            same_scope = (
                existing_link["role_key"] == role_key
                and existing_link["organization_id"] == organization_id
                and existing_link["location_id"] == location_id
                and existing_link["department_id"] == department_id
            )
            if not same_scope:
                return jsonify(error="تم ترحيل هذا الحساب إلى نطاق آخر بالفعل؛ يلزم إجراء تغيير صلاحية منفصل.", code="legacy_identity_already_mapped"), 409
            link = dict(existing_link)
        else:
            collision = conn.execute(
                "SELECT id FROM users WHERE email=? COLLATE NOCASE",
                (legacy["email"],),
            ).fetchone()
            if collision:
                return jsonify(error="البريد مرتبط بالفعل بهوية RBAC؛ يلزم حل التعارض يدوياً قبل الترحيل.", code="rbac_email_conflict"), 409
            rbac_user_id = uuid.uuid4().hex
            role = conn.execute("SELECT id FROM roles WHERE role_key=?", (role_key,)).fetchone()
            conn.execute(
                """INSERT INTO users(id,email,display_name,password_hash,token_version,status,
                   organization_id,location_id,department_id,created_at,updated_at)
                   VALUES(?,?,?,?,0,'active',?,?,?,?,?)""",
                (rbac_user_id, legacy["email"], legacy["email"], legacy["password_hash"],
                 organization_id, location_id, department_id, stamp, stamp),
            )
            conn.execute(
                """INSERT INTO user_roles(id,user_id,role_id,organization_id,location_id,
                   department_id,assigned_by,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                (uuid.uuid4().hex, rbac_user_id, role["id"], organization_id,
                 location_id, department_id, session["platform_admin_id"], stamp),
            )
            conn.execute(
                """INSERT INTO legacy_identity_links(id,legacy_tenant_id,legacy_user_id,
                   legacy_token_version,rbac_user_id,role_key,organization_id,location_id,
                   department_id,linked_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (uuid.uuid4().hex, legacy_tenant_id, legacy_user_id,
                 int(legacy["token_version"]), rbac_user_id, role_key, organization_id,
                 location_id, department_id, session["platform_admin_id"], stamp),
            )
            conn.execute(
                """INSERT INTO audit_logs(actor_user_id,event_type,action,resource_type,
                   resource_id,outcome,organization_id,location_id,department_id,
                   details_json,created_at) VALUES(?,'authorization','legacy_identity_migrated',
                   'legacy_user',?,'success',?,?,?,?,?)""",
                (session["platform_admin_id"], legacy_user_id, organization_id,
                 location_id, department_id,
                 '{"legacy_tenant_id":"' + legacy_tenant_id + '","role":"' + role_key + '"}',
                 stamp),
            )
            link = {
                "legacy_token_version": int(legacy["token_version"]),
                "rbac_user_id": rbac_user_id,
            }
            created = True

    # Revoke every old session for this identity. Compare-and-swap makes retries safe.
    with sqlite3.connect(registry_path) as legacy_conn:
        legacy_conn.execute(
            """UPDATE tenant_users SET token_version=token_version+1
               WHERE id=? AND tenant_id=? AND token_version=?""",
            (legacy_user_id, legacy_tenant_id, int(link["legacy_token_version"])),
        )
        current = legacy_conn.execute(
            "SELECT token_version FROM tenant_users WHERE id=? AND tenant_id=?",
            (legacy_user_id, legacy_tenant_id),
        ).fetchone()
    if not current or int(current[0]) <= int(link["legacy_token_version"]):
        return jsonify(error="تم إنشاء ربط RBAC لكن تعذر تأكيد إبطال الجلسات القديمة؛ أعد المحاولة.", code="legacy_session_revocation_pending"), 503
    return jsonify(
        ok=True, migrated=created, rbac_user_id=link["rbac_user_id"],
        role_key=role_key, organization_id=organization_id,
        location_id=location_id, department_id=department_id,
        legacy_sessions_revoked=True,
    ), 201 if created else 200



def _scoped_principal(user_id: str, organization_id: str, token_version: int) -> dict | None:
    """Resolve identity, active role and exact scope from the authoritative RBAC database."""
    with rbac.connect(_db_path()) as conn:
        rows = conn.execute(
            """SELECT u.id,u.email,u.status,u.organization_id,u.location_id,u.department_id,
                      u.token_version,o.status AS organization_status,
                      l.status AS location_status,d.status AS department_status,
                      r.role_key,r.scope_type,ur.organization_id AS role_org_id,
                      ur.location_id AS role_location_id,ur.department_id AS role_department_id
               FROM users u
               JOIN organizations o ON o.id=u.organization_id
               LEFT JOIN locations l ON l.id=u.location_id
               LEFT JOIN departments d ON d.id=u.department_id
               JOIN user_roles ur ON ur.user_id=u.id
               JOIN roles r ON r.id=ur.role_id
               WHERE u.id=? AND u.organization_id=?""",
            (user_id, organization_id),
        ).fetchall()
    if len(rows) != 1:
        return None
    row = dict(rows[0])
    if row["status"] != "active" or row["organization_status"] != "active":
        return None
    if int(row["token_version"]) != int(token_version):
        return None
    if row["location_id"] and row["location_status"] != "active":
        return None
    if row["department_id"] and row["department_status"] != "active":
        return None
    if (row["organization_id"], row["location_id"], row["department_id"]) != (
        row["role_org_id"], row["role_location_id"], row["role_department_id"]
    ):
        return None
    expected = {
        "organization_admin": ("organization", bool(row["organization_id"]), False, False),
        "location_manager": ("location", bool(row["organization_id"] and row["location_id"]), True, False),
        "client_worker": ("department", bool(row["organization_id"] and row["location_id"] and row["department_id"]), True, True),
    }
    policy = expected.get(row["role_key"])
    if not policy or row["scope_type"] != policy[0] or not policy[1]:
        return None
    return row


def _audit_scope_denial(principal: dict, action: str, resource_id: str | None,
                        requested: dict) -> None:
    import json
    stamp = _stamp()
    with rbac.connect(_db_path()) as conn:
        conn.execute(
            """INSERT INTO audit_logs(actor_user_id,event_type,action,resource_type,
               resource_id,outcome,organization_id,location_id,department_id,
               details_json,ip_address,user_agent,request_id,created_at)
               VALUES(?,'authorization',?,'scoped_record',?,'denied',?,?,?,?,?,?,?,?)""",
            (principal["id"], action, resource_id, principal["organization_id"],
             principal["location_id"], principal["department_id"],
             json.dumps({"requested_scope": requested, "path": request.path},
                        sort_keys=True, separators=(",", ":")),
             request.remote_addr, request.headers.get("User-Agent", "")[:512],
             request.headers.get("X-Request-ID", "")[:128], stamp),
        )


def _scope_allowed(principal: dict, organization_id: str,
                   location_id: str, department_id: str) -> bool:
    role = principal["role_key"]
    # The single Platform/Super Admin identity is the only platform-wide principal.
    if role == "super_admin":
        return True
    if organization_id != principal["organization_id"]:
        return False
    if role == "organization_admin":
        return True
    if location_id != principal["location_id"]:
        return False
    if role == "location_manager":
        return True
    return role == "client_worker" and department_id == principal["department_id"]


def _request_scoped_principal() -> dict | None:
    """Return an authoritative RBAC principal, including the mirrored platform admin."""
    if _platform_admin():
        return {
            "id": session["platform_admin_id"],
            "role_key": "super_admin",
            "organization_id": None,
            "location_id": None,
            "department_id": None,
        }
    user_id = session.get("mintora_rbac_user_id")
    organization_id = session.get("mintora_rbac_org_id")
    if not user_id or not organization_id:
        return None
    return _scoped_principal(
        user_id, organization_id, session.get("mintora_rbac_token_version", -1)
    )


def _init_scoped_records() -> None:
    with rbac.connect(_db_path()) as conn:
        conn.executescript(
            """CREATE TABLE IF NOT EXISTS scoped_records (
                   id TEXT PRIMARY KEY,
                   organization_id TEXT NOT NULL,
                   location_id TEXT NOT NULL,
                   department_id TEXT NOT NULL,
                   payload_json TEXT NOT NULL,
                   created_by TEXT NOT NULL REFERENCES users(id),
                   created_at TEXT NOT NULL,
                   FOREIGN KEY(organization_id) REFERENCES organizations(id),
                   FOREIGN KEY(location_id,organization_id)
                     REFERENCES locations(id,organization_id),
                   FOREIGN KEY(department_id,organization_id,location_id)
                     REFERENCES departments(id,organization_id,location_id)
               );
               CREATE INDEX IF NOT EXISTS idx_scoped_records_scope
                 ON scoped_records(organization_id,location_id,department_id,created_at);"""
        )


@auth_v2.before_request
def _enforce_scoped_api_guard():
    # Only these exact endpoints are anonymous; no prefix or wildcard exemptions.
    public = {
        "/api/v2/auth/register", "/api/v2/auth/login",
        "/api/v2/auth/session", "/api/v2/auth/forgot-password",
        "/api/v2/auth/reset-password",
    }
    if request.path in public:
        return None
    if _platform_admin():
        return None
    user_id = session.get("mintora_rbac_user_id")
    organization_id = session.get("mintora_rbac_org_id")
    token_version = session.get("mintora_rbac_token_version", -1)
    principal = _scoped_principal(user_id, organization_id, token_version) if user_id and organization_id else None
    if not principal:
        return jsonify(error="يلزم تسجيل الدخول بصلاحية ونطاق صالحين.", code="scoped_authentication_required"), 401
    # Role and scope are always reloaded from storage; session claims are never authoritative.
    session["mintora_rbac_role"] = principal["role_key"]
    session["mintora_rbac_location_id"] = principal["location_id"]
    session["mintora_rbac_department_id"] = principal["department_id"]
    if request.method not in ("GET", "HEAD", "OPTIONS") and not current_app.testing:
        supplied = request.headers.get("X-CSRF-Token", "")
        expected = session.get("mintora_csrf", "")
        if not supplied or not expected or not hmac.compare_digest(supplied, expected):
            return jsonify(error="رمز حماية الطلب غير صالح.", code="csrf_failed"), 403
    return None


@auth_v2.route("/api/v2/scoped/records", methods=["GET", "POST"])
def scoped_records():
    """Reference scoped data API; all filtering and authorization are server-side."""
    import json
    principal = _request_scoped_principal()
    if not principal:
        return jsonify(error="النطاق غير صالح.", code="scope_invalid"), 401
    user_id = principal["id"]
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        requested = {
            "organization_id": str(data.get("organization_id") or principal["organization_id"]),
            "location_id": str(data.get("location_id") or principal["location_id"] or ""),
            "department_id": str(data.get("department_id") or principal["department_id"] or ""),
        }
        if not _scope_allowed(principal, requested["organization_id"],
                              requested["location_id"], requested["department_id"]):
            _audit_scope_denial(principal, "scoped_record_create_denied", None, requested)
            return jsonify(error="محاولة الوصول خارج النطاق المصرح به.", code="scope_forbidden"), 403
        payload = data.get("payload")
        if not requested["location_id"] or not requested["department_id"]:
            return jsonify(error="يجب تحديد الفرع والقسم المستهدفين.", code="scope_required"), 400
        if not isinstance(payload, dict):
            return jsonify(error="محتوى السجل يجب أن يكون كائناً.", code="invalid_payload"), 400
        with rbac.connect(_db_path()) as conn:
            target = conn.execute(
                """SELECT 1 FROM departments d JOIN locations l
                   ON l.id=d.location_id AND l.organization_id=d.organization_id
                   WHERE d.id=? AND d.organization_id=? AND d.location_id=?
                     AND d.status='active' AND l.status='active'""",
                (requested["department_id"], requested["organization_id"],
                 requested["location_id"]),
            ).fetchone()
            if not target:
                return jsonify(error="الفرع أو القسم غير موجود ضمن المؤسسة المحددة.",
                               code="invalid_scope"), 400
        record_id, stamp = uuid.uuid4().hex, _stamp()
        with rbac.connect(_db_path()) as conn:
            conn.execute(
                """INSERT INTO scoped_records
                   (id,organization_id,location_id,department_id,payload_json,created_by,created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (record_id, requested["organization_id"], requested["location_id"],
                 requested["department_id"], json.dumps(payload, ensure_ascii=False),
                 user_id, stamp),
            )
        return jsonify(ok=True, record_id=record_id), 201
    with rbac.connect(_db_path()) as conn:
        if principal["role_key"] == "super_admin":
            rows = conn.execute(
                "SELECT id,organization_id,location_id,department_id,payload_json,created_at FROM scoped_records ORDER BY created_at DESC"
            ).fetchall()
        elif principal["role_key"] == "organization_admin":
            rows = conn.execute(
                "SELECT id,organization_id,location_id,department_id,payload_json,created_at FROM scoped_records WHERE organization_id=? ORDER BY created_at DESC",
                (principal["organization_id"],),
            ).fetchall()
        elif principal["role_key"] == "location_manager":
            rows = conn.execute(
                "SELECT id,organization_id,location_id,department_id,payload_json,created_at FROM scoped_records WHERE organization_id=? AND location_id=? ORDER BY created_at DESC",
                (principal["organization_id"], principal["location_id"]),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id,organization_id,location_id,department_id,payload_json,created_at FROM scoped_records WHERE organization_id=? AND location_id=? AND department_id=? ORDER BY created_at DESC",
                (principal["organization_id"], principal["location_id"], principal["department_id"]),
            ).fetchall()
    return jsonify(records=[{**dict(row), "payload": json.loads(row["payload_json"])} for row in rows])


@auth_v2.get("/api/v2/scoped/records/<record_id>")
def get_scoped_record(record_id: str):
    import json
    principal = _request_scoped_principal()
    if not principal:
        return jsonify(error="النطاق غير صالح.", code="scope_invalid"), 401
    with rbac.connect(_db_path()) as conn:
        row = conn.execute(
            "SELECT * FROM scoped_records WHERE id=?", (record_id,)
        ).fetchone()
    if not row:
        return jsonify(error="السجل غير موجود.", code="not_found"), 404
    requested = {
        "organization_id": row["organization_id"],
        "location_id": row["location_id"],
        "department_id": row["department_id"],
    }
    if not _scope_allowed(principal, requested["organization_id"],
                          requested["location_id"], requested["department_id"]):
        _audit_scope_denial(principal, "scoped_record_read_denied", record_id, requested)
        return jsonify(error="محاولة الوصول خارج النطاق المصرح به.", code="scope_forbidden"), 403
    result = dict(row)
    result["payload"] = json.loads(result.pop("payload_json"))
    return jsonify(record=result)

@auth_v2.route("/api/v2/scoped/records/<record_id>", methods=["PUT", "PATCH", "DELETE"])
def mutate_scoped_record(record_id: str):
    """Update/delete only after resolving persisted owner scope from the database."""
    import json
    principal = _request_scoped_principal()
    if not principal:
        return jsonify(error="النطاق غير صالح.", code="scope_invalid"), 401
    with rbac.connect(_db_path()) as conn:
        row = conn.execute(
            """SELECT id,organization_id,location_id,department_id,created_by
               FROM scoped_records WHERE id=?""",
            (record_id,),
        ).fetchone()
        if not row:
            return jsonify(error="السجل غير موجود.", code="not_found"), 404
        owner = dict(row)
        requested = {
            "organization_id": owner["organization_id"],
            "location_id": owner["location_id"],
            "department_id": owner["department_id"],
        }
        if not _scope_allowed(principal, requested["organization_id"],
                              requested["location_id"], requested["department_id"]):
            action = "scoped_record_delete_denied" if request.method == "DELETE" else "scoped_record_update_denied"
            _audit_scope_denial(principal, action, record_id, requested)
            return jsonify(error="محاولة الوصول خارج النطاق المصرح به.", code="scope_forbidden"), 403
        # Workers may mutate only records they created; elevated scoped roles
        # can manage records within their persisted organization/location scope.
        if principal["role_key"] == "client_worker" and owner["created_by"] != principal["id"]:
            action = "scoped_record_delete_denied" if request.method == "DELETE" else "scoped_record_update_denied"
            _audit_scope_denial(principal, action, record_id, requested)
            return jsonify(error="لا تملك صلاحية تعديل أو حذف هذا السجل.", code="resource_owner_forbidden"), 403
        if request.method == "DELETE":
            conn.execute("DELETE FROM scoped_records WHERE id=?", (record_id,))
            return jsonify(ok=True, deleted=True)
        data = request.get_json(silent=True) or {}
        payload = data.get("payload")
        if not isinstance(payload, dict):
            return jsonify(error="محتوى السجل يجب أن يكون كائناً.", code="invalid_payload"), 400
        conn.execute(
            "UPDATE scoped_records SET payload_json=? WHERE id=?",
            (json.dumps(payload, ensure_ascii=False), record_id),
        )
        return jsonify(ok=True, updated=True, record_id=record_id)



def _init_scoped_offices() -> None:
    """Create the RBAC-native office ownership registry; legacy tenant tables stay untouched."""
    with rbac.connect(_db_path()) as conn:
        conn.executescript(
            """CREATE TABLE IF NOT EXISTS office_scope (
                   office_id TEXT PRIMARY KEY,
                   title TEXT NOT NULL CHECK(length(trim(title)) BETWEEN 2 AND 120),
                   slug TEXT NOT NULL COLLATE NOCASE
                       CHECK(length(trim(slug)) BETWEEN 2 AND 64),
                   specialty TEXT NOT NULL CHECK(length(trim(specialty)) BETWEEN 2 AND 120),
                   status TEXT NOT NULL DEFAULT 'active'
                       CHECK(status IN ('active','suspended','disabled')),
                   organization_id TEXT NOT NULL,
                   location_id TEXT NOT NULL,
                   department_id TEXT NOT NULL,
                   created_by TEXT NOT NULL,
                   created_at TEXT NOT NULL,
                   updated_at TEXT NOT NULL,
                   UNIQUE(organization_id, slug),
                   FOREIGN KEY(organization_id) REFERENCES organizations(id) ON DELETE RESTRICT,
                   FOREIGN KEY(location_id, organization_id)
                       REFERENCES locations(id, organization_id) ON DELETE RESTRICT,
                   FOREIGN KEY(department_id, organization_id, location_id)
                       REFERENCES departments(id, organization_id, location_id) ON DELETE RESTRICT,
                   FOREIGN KEY(created_by) REFERENCES users(id) ON DELETE RESTRICT
               );
               CREATE INDEX IF NOT EXISTS idx_office_scope_org_location_department
                 ON office_scope(organization_id,location_id,department_id,status);
               CREATE TRIGGER IF NOT EXISTS office_scope_owner_immutable
                 BEFORE UPDATE OF office_id,organization_id,location_id,department_id,created_by
                 ON office_scope
                 BEGIN
                   SELECT RAISE(ABORT, 'office ownership is immutable');
                 END;"""
        )


def _office_scope_allowed(principal: dict, owner: dict) -> bool:
    role = principal["role_key"]
    if role == "super_admin":
        return True
    if owner["organization_id"] != principal.get("organization_id"):
        return False
    if role == "organization_admin":
        return True
    if owner["location_id"] != principal.get("location_id"):
        return False
    if role == "location_manager":
        return True
    return (
        role == "client_worker"
        and owner["department_id"] == principal.get("department_id")
    )


def _office_scope_target_valid(conn, organization_id: str,
                               location_id: str, department_id: str) -> bool:
    row = conn.execute(
        """SELECT 1 FROM departments d
           JOIN locations l ON l.id=d.location_id
             AND l.organization_id=d.organization_id
           JOIN organizations o ON o.id=d.organization_id
           WHERE d.id=? AND d.organization_id=? AND d.location_id=?
             AND d.status='active' AND l.status='active' AND o.status='active'""",
        (department_id, organization_id, location_id),
    ).fetchone()
    return row is not None


def _office_audit(conn, principal: dict, action: str, outcome: str,
                  *, office_id: str | None = None, details: dict | None = None) -> None:
    conn.execute(
        """INSERT INTO audit_logs(actor_user_id,event_type,action,resource_type,
           resource_id,outcome,organization_id,location_id,department_id,
           details_json,ip_address,user_agent,request_id,created_at)
           VALUES(?,'authorization',?,'office',?,?,?,?,?,?,?,?,?,?)""",
        (principal["id"], action, office_id, outcome,
         principal.get("organization_id"), principal.get("location_id"),
         principal.get("department_id"),
         json.dumps(details or {}, ensure_ascii=False, sort_keys=True),
         request.remote_addr, request.headers.get("User-Agent", "")[:512],
         request.headers.get("X-Request-ID", "")[:128], _stamp()),
    )


def _office_public_row(row) -> dict:
    return {
        "office_id": row["office_id"],
        "title": row["title"],
        "slug": row["slug"],
        "specialty": row["specialty"],
        "status": row["status"],
        "organization_id": row["organization_id"],
        "location_id": row["location_id"],
        "department_id": row["department_id"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


@auth_v2.route("/api/v2/scoped/offices", methods=["GET", "POST"])
def scoped_office_directory():
    """RBAC-native office CRUD root; never reads or opens legacy office routes."""
    principal = _request_scoped_principal()
    if not principal:
        return jsonify(error="النطاق غير صالح.", code="scope_invalid"), 401

    if request.method == "GET":
        role = principal["role_key"]
        with rbac.connect(_db_path()) as conn:
            if role == "super_admin":
                rows = conn.execute(
                    "SELECT * FROM office_scope WHERE status <> 'disabled' ORDER BY created_at DESC LIMIT 1000"
                ).fetchall()
            elif role == "organization_admin":
                rows = conn.execute(
                    """SELECT * FROM office_scope WHERE organization_id=? AND status <> 'disabled'
                       ORDER BY created_at DESC LIMIT 1000""",
                    (principal["organization_id"],),
                ).fetchall()
            elif role == "location_manager":
                rows = conn.execute(
                    """SELECT * FROM office_scope WHERE organization_id=? AND location_id=?
                       AND status <> 'disabled' ORDER BY created_at DESC LIMIT 1000""",
                    (principal["organization_id"], principal["location_id"]),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT * FROM office_scope WHERE organization_id=?
                       AND location_id=? AND department_id=? AND status <> 'disabled'
                       ORDER BY created_at DESC LIMIT 1000""",
                    (principal["organization_id"], principal["location_id"],
                     principal["department_id"]),
                ).fetchall()
            _office_audit(conn, principal, "office_directory_read", "success",
                          details={"returned_count": len(rows)})
        return jsonify(offices=[_office_public_row(row) for row in rows])

    data = request.get_json(silent=True) or {}
    title = str(data.get("title") or "").strip()
    slug = str(data.get("slug") or "").strip().lower()
    specialty = str(data.get("specialty") or "").strip()
    organization_id = str(data.get("organization_id") or "")
    location_id = str(data.get("location_id") or "")
    department_id = str(data.get("department_id") or "")
    requested = {
        "organization_id": organization_id,
        "location_id": location_id,
        "department_id": department_id,
    }
    creator_allowed = principal["role_key"] in {
        "super_admin", "organization_admin", "location_manager"
    }
    with rbac.connect(_db_path()) as conn:
        scope_valid = _office_scope_target_valid(
            conn, organization_id, location_id, department_id
        ) if all(requested.values()) else False
        scope_allowed = _office_scope_allowed(principal, requested)
        if not creator_allowed or not scope_valid or not scope_allowed:
            _office_audit(conn, principal, "office_create_denied", "denied",
                          details={"requested_scope": requested,
                                   "creator_role": principal["role_key"]})
            return jsonify(error="غير مصرح بإنشاء مكتب في هذا النطاق.",
                           code="scope_forbidden"), 403
        if (not 2 <= len(title) <= 120 or not 2 <= len(specialty) <= 120
                or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,63}", slug)):
            return jsonify(error="بيانات المكتب غير صالحة.", code="invalid_office"), 400
        office_id, stamp = uuid.uuid4().hex, _stamp()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """INSERT INTO office_scope
                   (office_id,title,slug,specialty,status,organization_id,location_id,
                    department_id,created_by,created_at,updated_at)
                   VALUES(?,?,?,?, 'active',?,?,?,?,?,?)""",
                (office_id, title, slug, specialty, organization_id, location_id,
                 department_id, principal["id"], stamp, stamp),
            )
            _office_audit(conn, principal, "office_create", "success",
                          office_id=office_id, details={"slug": slug})
        except sqlite3.IntegrityError:
            return jsonify(error="معرّف المكتب مستخدم بالفعل أو النطاق غير صالح.",
                           code="office_conflict"), 409
    return jsonify(ok=True, office_id=office_id, status="active",
                   organization_id=organization_id, location_id=location_id,
                   department_id=department_id), 201


@auth_v2.route("/api/v2/scoped/offices/<office_id>", methods=["GET", "PATCH", "DELETE"])
def scoped_office_detail(office_id: str):
    principal = _request_scoped_principal()
    if not principal:
        return jsonify(error="النطاق غير صالح.", code="scope_invalid"), 401

    with rbac.connect(_db_path()) as conn:
        if request.method == "GET":
            row = conn.execute(
                "SELECT * FROM office_scope WHERE office_id=?", (office_id,)
            ).fetchone()
            if not row:
                return jsonify(error="المكتب غير موجود.", code="not_found"), 404
            owner = dict(row)
            if not _office_scope_allowed(principal, owner):
                _office_audit(conn, principal, "office_read_denied", "denied",
                              office_id=office_id,
                              details={"target_scope": {
                                  "organization_id": owner["organization_id"],
                                  "location_id": owner["location_id"],
                                  "department_id": owner["department_id"],
                              }})
                return jsonify(error="محاولة الوصول خارج النطاق المصرح به.",
                               code="scope_forbidden"), 403
            _office_audit(conn, principal, "office_read", "success", office_id=office_id)
            return jsonify(office=_office_public_row(row))

        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM office_scope WHERE office_id=?", (office_id,)
        ).fetchone()
        if not row:
            return jsonify(error="المكتب غير موجود.", code="not_found"), 404
        owner = dict(row)
        action = "office_delete" if request.method == "DELETE" else "office_update"
        if principal["role_key"] == "client_worker" or not _office_scope_allowed(principal, owner):
            _office_audit(conn, principal, action + "_denied", "denied",
                          office_id=office_id,
                          details={"target_scope": {
                              "organization_id": owner["organization_id"],
                              "location_id": owner["location_id"],
                              "department_id": owner["department_id"],
                          }})
            return jsonify(error="غير مصرح بتعديل أو حذف هذا المكتب.",
                           code="scope_forbidden"), 403

        if request.method == "DELETE":
            stamp = _stamp()
            conn.execute(
                "UPDATE office_scope SET status='disabled',updated_at=? WHERE office_id=?",
                (stamp, office_id),
            )
            _office_audit(conn, principal, "office_delete", "success", office_id=office_id)
            return jsonify(ok=True, office_id=office_id, deleted=True, status="disabled")

        data = request.get_json(silent=True) or {}
        immutable = {"office_id", "organization_id", "location_id",
                     "department_id", "created_by", "slug"}
        if immutable.intersection(data):
            _office_audit(conn, principal, "office_update_denied", "denied",
                          office_id=office_id,
                          details={"reason": "immutable_owner_or_identifier_fields"})
            return jsonify(error="ملكية المكتب ومعرّفاته غير قابلة للتغيير عبر هذه الواجهة.",
                           code="office_scope_immutable"), 403
        updates, values = [], []
        for field in ("title", "specialty"):
            if field in data:
                value = str(data[field] or "").strip()
                if not 2 <= len(value) <= 120:
                    return jsonify(error="بيانات المكتب غير صالحة.", code="invalid_office"), 400
                updates.append(f"{field}=?")
                values.append(value)
        if "status" in data:
            status = str(data["status"] or "")
            if status not in {"active", "suspended"}:
                return jsonify(error="حالة المكتب غير صالحة.", code="invalid_status"), 400
            updates.append("status=?")
            values.append(status)
        if not updates:
            return jsonify(error="لا توجد تغييرات صالحة.", code="empty_update"), 400
        stamp = _stamp()
        values.extend([stamp, office_id])
        conn.execute(
            f"UPDATE office_scope SET {', '.join(updates)},updated_at=? WHERE office_id=?",
            values,
        )
        _office_audit(conn, principal, "office_update", "success", office_id=office_id,
                      details={"updated_fields": [field.split("=")[0] for field in updates]})
        return jsonify(ok=True, office_id=office_id, updated=True)

def register_auth_v2(app, rbac_db_path: str, platform_admin_db_path: str,
                      tenant_registry_db_path: str | None = None) -> None:
    app.config["MINTORA_RBAC_DB_PATH"] = rbac_db_path
    app.config["PLATFORM_ADMIN_DB_PATH"] = platform_admin_db_path
    if tenant_registry_db_path:
        app.config["MINTORA_TENANT_REGISTRY_PATH"] = tenant_registry_db_path
    with app.app_context():
        _init_auth_tables()
        _init_scoped_records()
        _init_scoped_offices()
        _sync_platform_admin_identity()
    app.register_blueprint(auth_v2)
    from office_scope_resources import register_office_resources
    register_office_resources(app)
    from dynamic_component_registry import register_dcr
    register_dcr(app)
