"""Isolated, short-lived administrative session cookie backed by canonical RBAC identity."""
from __future__ import annotations

import hmac
import os
import secrets
import sqlite3
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request, session
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

import mintora_rbac as rbac

admin_sessions = Blueprint("mintora_admin_sessions", __name__)
COOKIE_NAME = "mintora_admin_session"
COOKIE_PATH = "/api/v2/admin"
MAX_AGE_SECONDS = 1800
ALLOWED_ROLES = {"super_admin", "organization_admin", "location_manager"}


def _serializer():
    key = str(current_app.config.get("MINTORA_ADMIN_SESSION_SECRET") or "")
    if len(key) < 32:
        raise RuntimeError("dedicated_admin_session_secret_unavailable")
    return URLSafeTimedSerializer(key, salt="mintora-admin-session-v1")


def resolve_admin_principal(user_id: str, token_version: int) -> dict | None:
    """Reload the canonical RBAC principal; cookie claims never grant role or scope."""
    path = current_app.config.get("MINTORA_RBAC_DB_PATH")
    if not path or not Path(path).is_file():
        return None
    try:
        with rbac.connect(path) as conn:
            rows = conn.execute(
                """SELECT u.id,u.status,u.token_version,u.organization_id,u.location_id,
                          u.department_id,r.role_key,r.scope_type,
                          ur.organization_id AS role_org_id,
                          ur.location_id AS role_location_id,
                          ur.department_id AS role_department_id,
                          o.status AS organization_status,l.status AS location_status,
                          d.status AS department_status
                   FROM users u
                   JOIN user_roles ur ON ur.user_id=u.id
                   JOIN roles r ON r.id=ur.role_id
                   LEFT JOIN organizations o ON o.id=u.organization_id
                   LEFT JOIN locations l ON l.id=u.location_id
                   LEFT JOIN departments d ON d.id=u.department_id
                   WHERE u.id=?""",
                (str(user_id),),
            ).fetchall()
    except sqlite3.Error:
        current_app.logger.exception("Admin session principal lookup failed")
        return None
    if len(rows) != 1:
        return None
    row = dict(rows[0])
    if row["status"] != "active" or int(row["token_version"]) != int(token_version):
        return None
    if row["role_key"] not in ALLOWED_ROLES:
        return None
    if row["role_key"] == "super_admin":
        if any(row[key] is not None for key in (
            "organization_id", "location_id", "department_id",
            "role_org_id", "role_location_id", "role_department_id",
        )) or row["scope_type"] != "platform":
            return None
    else:
        if not row["organization_id"] or row["organization_status"] != "active":
            return None
        if row["role_org_id"] != row["organization_id"]:
            return None
        if row["role_location_id"] != row["location_id"]:
            return None
        if row["role_department_id"] != row["department_id"]:
            return None
        if row["role_key"] == "organization_admin":
            if row["scope_type"] != "organization" or row["location_id"] or row["department_id"]:
                return None
        elif row["role_key"] == "location_manager":
            if (row["scope_type"] != "location" or not row["location_id"]
                    or row["location_status"] != "active" or row["department_id"]):
                return None
    return row


def issue_admin_cookie(response, principal: dict) -> str:
    csrf = secrets.token_urlsafe(32)
    token = _serializer().dumps({
        "sub": principal["id"],
        "tv": int(principal["token_version"]),
        "csrf": csrf,
        "nonce": secrets.token_urlsafe(16),
    })
    response.set_cookie(
        COOKIE_NAME, token, max_age=MAX_AGE_SECONDS, httponly=True,
        secure=bool(current_app.config.get("SESSION_COOKIE_SECURE", False)),
        samesite="Strict", path=COOKIE_PATH,
    )
    return csrf


def clear_admin_cookie(response) -> None:
    response.delete_cookie(COOKIE_NAME, path=COOKIE_PATH, httponly=True,
                           secure=bool(current_app.config.get("SESSION_COOKIE_SECURE", False)),
                           samesite="Strict")


def current_admin_principal() -> tuple[dict | None, str | None]:
    token = request.cookies.get(COOKIE_NAME, "")
    if not token:
        return None, "admin_session_required"
    try:
        claims = _serializer().loads(token, max_age=MAX_AGE_SECONDS)
    except RuntimeError:
        return None, "admin_session_unavailable"
    except SignatureExpired:
        return None, "admin_session_expired"
    except BadSignature:
        return None, "admin_session_invalid"
    if not isinstance(claims, dict) or not claims.get("sub") or not claims.get("csrf"):
        return None, "admin_session_invalid"
    principal = resolve_admin_principal(claims["sub"], claims.get("tv", -1))
    if not principal:
        return None, "admin_principal_inactive"
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        supplied = request.headers.get("X-Admin-CSRF", "")
        if not supplied or not hmac.compare_digest(str(claims["csrf"]), supplied):
            return None, "admin_csrf_failed"
    return principal, None


@admin_sessions.post("/api/v2/admin/session")
def create_admin_session():
    """Exchange a valid canonical RBAC login for a separately scoped admin cookie."""
    user_id = session.get("mintora_rbac_user_id")
    token_version = session.get("mintora_rbac_token_version", -1)
    if not session.get("mintora_rbac_authenticated") or not user_id:
        return jsonify(error="يلزم تسجيل الدخول عبر RBAC أولاً.", code="rbac_session_required"), 401
    try:
        principal = resolve_admin_principal(user_id, token_version)
    except RuntimeError:
        return jsonify(error="مفتاح جلسة الإدارة المنفصل غير مهيأ.", code="admin_session_unavailable"), 503
    if not principal:
        return jsonify(error="الهوية أو الصلاحية الإدارية غير صالحة.", code="admin_principal_invalid"), 403
    response = jsonify(ok=True, admin_session=True, role=principal["role_key"],
                       csrf_header="X-Admin-CSRF")
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    try:
        csrf = issue_admin_cookie(response, principal)
    except RuntimeError:
        return jsonify(error="مفتاح جلسة الإدارة المنفصل غير مهيأ.", code="admin_session_unavailable"), 503
    payload = response.get_json()
    payload["csrf_token"] = csrf
    response.set_data(current_app.json.dumps(payload))
    return response


@admin_sessions.delete("/api/v2/admin/session")
def delete_admin_session():
    response = jsonify(ok=True, admin_session=False)
    response.headers["Cache-Control"] = "no-store"
    clear_admin_cookie(response)
    return response


@admin_sessions.get("/api/v2/admin/session")
def inspect_admin_session():
    principal, error = current_admin_principal()
    if not principal:
        return jsonify(authenticated=False, code=error), 401
    response = jsonify(authenticated=True, role=principal["role_key"],
                       organization_id=principal["organization_id"],
                       location_id=principal["location_id"],
                       department_id=principal["department_id"])
    response.headers["Cache-Control"] = "no-store"
    return response


def register_admin_sessions(app) -> None:
    # Deliberately do not reuse Flask/RBAC SECRET_KEY for the independent admin cookie.
    configured_secret = os.environ.get("MINTORA_ADMIN_SESSION_SECRET", "").strip()
    if configured_secret:
        app.config["MINTORA_ADMIN_SESSION_SECRET"] = configured_secret
    elif not app.config.get("MINTORA_ADMIN_SESSION_SECRET"):
        app.config["MINTORA_ADMIN_SESSION_SECRET"] = None
    app.register_blueprint(admin_sessions)
