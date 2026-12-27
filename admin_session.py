"""Separate short-lived admin cookie backed by the canonical RBAC principal."""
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
ALLOWED_ROLES = {"super_admin", "security_reviewer", "auditor"}


def _serializer():
    key = str(current_app.config.get("MINTORA_ADMIN_SESSION_SECRET") or "")
    if len(key) < 32:
        raise RuntimeError("dedicated_admin_session_secret_unavailable")
    return URLSafeTimedSerializer(key, salt="mintora-admin-session-v1")


def _record_session_audit(action: str, outcome: str, actor_id: str | None = None,
                          details: dict | None = None) -> None:
    path = current_app.config.get("MINTORA_RBAC_DB_PATH")
    if not path or not Path(path).is_file():
        raise RuntimeError("admin_session_audit_store_unavailable")
    rbac.record_audit(
        str(path),
        event_type="security",
        action=action,
        resource_type="admin_session",
        actor_user_id=actor_id,
        outcome=outcome,
        details=details or {},
        ip_address=request.remote_addr or "",
        user_agent=request.headers.get("User-Agent", ""),
        request_id=request.headers.get("X-Request-ID", ""),
    )


def resolve_admin_principal(user_id: str, token_version: int) -> dict | None:
    """Reload canonical RBAC identity; role and scope are never taken from cookie/body."""
    path = current_app.config.get("MINTORA_RBAC_DB_PATH")
    if not path or not Path(path).is_file():
        return None
    try:
        with rbac.connect(str(path)) as conn:
            rows = conn.execute(
                """SELECT u.id,u.status,u.token_version,u.organization_id,u.location_id,
                          u.department_id,r.role_key,r.scope_type,
                          ur.organization_id AS role_org_id,
                          ur.location_id AS role_location_id,
                          ur.department_id AS role_department_id
                   FROM users u
                   JOIN user_roles ur ON ur.user_id=u.id
                   JOIN roles r ON r.id=ur.role_id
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
    if row["role_key"] not in ALLOWED_ROLES or row["scope_type"] != "platform":
        return None
    if any(row[key] is not None for key in (
        "organization_id", "location_id", "department_id",
        "role_org_id", "role_location_id", "role_department_id",
    )):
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
    response.delete_cookie(
        COOKIE_NAME, path=COOKIE_PATH, httponly=True,
        secure=bool(current_app.config.get("SESSION_COOKIE_SECURE", False)),
        samesite="Strict",
    )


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
        try:
            _record_session_audit("admin_session_issue_denied", "denied", details={"reason": "rbac_session_required"})
        except Exception:
            current_app.logger.exception("Admin session denial audit failed")
            return jsonify(error="سجل التدقيق غير متاح؛ تم إيقاف الطلب.", code="audit_unavailable"), 503
        return jsonify(error="يلزم تسجيل الدخول عبر RBAC أولاً.", code="rbac_session_required"), 401
    principal = resolve_admin_principal(user_id, token_version)
    if not principal:
        try:
            _record_session_audit(
                "admin_session_issue_denied", "denied", actor_id=str(user_id),
                details={"reason": "admin_principal_invalid"},
            )
        except Exception:
            current_app.logger.exception("Admin session denial audit failed")
            return jsonify(error="سجل التدقيق غير متاح؛ تم إيقاف الطلب.", code="audit_unavailable"), 503
        return jsonify(error="الهوية أو الصلاحية الإدارية غير صالحة.", code="admin_principal_invalid"), 403
    try:
        _record_session_audit("admin_session_issued", "success", actor_id=principal["id"],
                              details={"effective_role": principal["role_key"]})
        response = jsonify(ok=True, admin_session=True, role=principal["role_key"],
                           csrf_header="X-Admin-CSRF")
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        csrf = issue_admin_cookie(response, principal)
        payload = response.get_json()
        payload["csrf_token"] = csrf
        response.set_data(current_app.json.dumps(payload))
        return response
    except RuntimeError:
        current_app.logger.exception("Admin session signing or audit is unavailable")
        return jsonify(error="مفتاح الجلسة أو سجل التدقيق غير متاح.", code="admin_session_unavailable"), 503


@admin_sessions.delete("/api/v2/admin/session")
def delete_admin_session():
    principal, error = current_admin_principal()
    if not principal:
        authenticated_user = bool(session.get("mintora_rbac_authenticated") or session.get("mintora_authenticated"))
        try:
            _record_session_audit(
                "admin_session_delete_denied", "denied",
                actor_id=session.get("mintora_rbac_user_id"),
                details={"reason": error or "admin_session_invalid"},
            )
        except Exception:
            current_app.logger.exception("Admin session denial audit failed")
            return jsonify(error="سجل التدقيق غير متاح؛ تم إيقاف الطلب.", code="audit_unavailable"), 503
        status = 403 if authenticated_user or error == "admin_csrf_failed" else 401
        return jsonify(error="جلسة الإدارة غير صالحة أو غير موجودة.", code=error), status
    try:
        _record_session_audit("admin_session_ended", "success", actor_id=principal["id"],
                              details={"effective_role": principal["role_key"]})
    except Exception:
        current_app.logger.exception("Admin session logout audit failed")
        return jsonify(error="تعذر تسجيل إنهاء الجلسة؛ لم يتم تغييرها.", code="audit_unavailable"), 503
    response = jsonify(ok=True, admin_session=False)
    response.headers["Cache-Control"] = "no-store"
    clear_admin_cookie(response)
    return response


@admin_sessions.get("/api/v2/admin/session")
def inspect_admin_session():
    principal, error = current_admin_principal()
    if not principal:
        try:
            _record_session_audit("admin_session_read_denied", "denied",
                                  details={"reason": error or "admin_session_invalid"})
        except Exception:
            current_app.logger.exception("Admin session denial audit failed")
            return jsonify(error="سجل التدقيق غير متاح؛ تم إيقاف الطلب.", code="audit_unavailable"), 503
        return jsonify(authenticated=False, code=error), 401
    response = jsonify(
        authenticated=True,
        role=principal["role_key"],
        organization_id=None,
        location_id=None,
        department_id=None,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def register_admin_sessions(app) -> None:
    configured_secret = os.environ.get("MINTORA_ADMIN_SESSION_SECRET", "").strip()
    if configured_secret:
        app.config["MINTORA_ADMIN_SESSION_SECRET"] = configured_secret
    elif not app.config.get("MINTORA_ADMIN_SESSION_SECRET"):
        app.config["MINTORA_ADMIN_SESSION_SECRET"] = None
    if "mintora_admin_sessions" not in app.blueprints:
        app.register_blueprint(admin_sessions)
