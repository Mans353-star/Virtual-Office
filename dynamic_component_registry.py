"""RBAC-scoped Dynamic Component Registry control plane.

No schema is applied here. The registry uses only a separately provisioned DCR
database path and fails closed when that database/schema or append-only audit is
unavailable. Uploaded content is JSON declarative data only; it is never executed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, current_app, g, jsonify, request

from admin_session import (
    current_admin_principal, register_admin_sessions,
)
from dcr_schema import DCR_SCHEMA_VERSION

dcr = Blueprint("dynamic_component_registry", __name__, url_prefix="/api/v2/admin/dcr")
COMPONENT_TYPES = {
    "office_definition", "logic_definition", "tool_definition",
    "skill_definition", "configuration_bundle",
}
FORBIDDEN_KEYS = {
    "python_code", "javascript_code", "shell_command", "eval", "exec",
    "dynamic_import", "raw_sql", "filesystem_path", "arbitrary_url",
    "environment_variables", "credentials", "secret_values",
}
MANIFEST_KEYS = {
    "manifest_version", "component", "version", "scope", "dependencies",
    "capabilities", "permissions", "configuration", "acceptance",
}
COMPONENT_KEYS = {"key", "type", "display_name", "description"}
VERSION_KEYS = {"number", "compatibility"}
MAX_MANIFEST_BYTES = 262144


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _registry_path() -> str | None:
    value = current_app.config.get("MINTORA_DCR_DB_PATH")
    return str(value) if value else None


@contextmanager
def _transaction(conn):
    """Commit atomically and always close the dedicated registry connection."""
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _connect():
    """Open only an existing dedicated DCR file; never create or initialize it."""
    path = _registry_path()
    if not path or path == ":memory:" or not Path(path).is_file():
        raise RuntimeError("dcr_database_unavailable")
    resolved = str(Path(path).resolve())
    protected = (
        current_app.config.get("MINTORA_RBAC_DB_PATH"),
        current_app.config.get("PLATFORM_ADMIN_DB_PATH"),
        current_app.config.get("MINTORA_TENANT_REGISTRY_PATH"),
    )
    if any(item and resolved == str(Path(item).resolve()) for item in protected):
        raise RuntimeError("dcr_database_must_be_dedicated")
    conn = sqlite3.connect(resolved, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    required = {
        "dcr_components", "dcr_component_versions", "dcr_artifacts",
        "dcr_gate_runs", "dcr_lifecycle_events", "dcr_audit_events",
    }
    found = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    if not required.issubset(found):
        conn.close()
        raise RuntimeError("dcr_schema_not_provisioned")
    return conn


def _append_audit(conn, action: str, decision: str, reason: str,
                  principal: dict | None = None, component_id: str | None = None,
                  version_id: str | None = None, evidence_sha256: str | None = None):
    """Append a hash-chained audit event in the caller's transaction."""
    last = conn.execute(
        "SELECT event_hash FROM dcr_audit_events ORDER BY event_timestamp DESC,rowid DESC LIMIT 1"
    ).fetchone()
    previous = last["event_hash"] if last else None
    actor = principal or {}
    event = {
        "audit_id": uuid.uuid4().hex,
        "event_timestamp": _now(),
        "correlation_id": request.headers.get("X-Request-ID", "")[:128] or uuid.uuid4().hex,
        "actor_user_id": actor.get("id"),
        "effective_role": actor.get("role_key"),
        "organization_id": actor.get("organization_id"),
        "location_id": actor.get("location_id"),
        "department_id": actor.get("department_id"),
        "component_id": component_id,
        "version_id": version_id,
        "action": action,
        "decision": decision,
        "reason_code": reason,
        "evidence_sha256": evidence_sha256,
        "previous_event_hash": previous,
    }
    event["event_hash"] = hashlib.sha256(
        ((previous or "") + _canonical(event)).encode("utf-8")
    ).hexdigest()
    conn.execute(
        """INSERT INTO dcr_audit_events(
           audit_id,event_timestamp,correlation_id,actor_user_id,effective_role,
           organization_id,location_id,department_id,component_id,version_id,
           action,decision,reason_code,evidence_sha256,previous_event_hash,event_hash
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        tuple(event[key] for key in (
            "audit_id", "event_timestamp", "correlation_id", "actor_user_id",
            "effective_role", "organization_id", "location_id", "department_id",
            "component_id", "version_id", "action", "decision", "reason_code",
            "evidence_sha256", "previous_event_hash", "event_hash",
        )),
    )


def _audit_denial(action: str, reason: str):
    try:
        with _transaction(_connect()) as conn:
            _append_audit(conn, action, "deny", reason)
    except (sqlite3.Error, RuntimeError):
        current_app.logger.exception("DCR denial audit unavailable; request failed closed")
        return jsonify(error="سجل التدقيق أو قاعدة DCR غير متاح؛ تم إيقاف الطلب.", code="dcr_audit_unavailable"), 503
    return None


@dcr.before_request
def _require_admin_session():
    if request.method == "OPTIONS":
        return None
    principal, error = current_admin_principal()
    if not principal:
        failed = _audit_denial("admin_session_denied", error or "admin_session_invalid")
        if failed:
            return failed
        return jsonify(error="جلسة الإدارة غير صالحة أو غير موجودة.", code=error), 401
    if principal["role_key"] not in {"super_admin", "organization_admin", "location_manager"}:
        failed = _audit_denial("registry_access_denied", "role_not_allowed")
        if failed:
            return failed
        return jsonify(error="غير مصرح بإدارة المكونات.", code="registry_forbidden"), 403
    g.dcr_principal = principal


def _open_or_503():
    try:
        return _connect(), None
    except (sqlite3.Error, RuntimeError):
        current_app.logger.exception("Dedicated DCR database/schema unavailable")
        return None, (jsonify(error="قاعدة DCR المنفصلة غير مهيأة؛ لم يتم إنشاء أو تعديل أي جدول.", code="dcr_schema_unavailable"), 503)


def _owner_scope(principal: dict) -> dict:
    role = principal["role_key"]
    if role == "super_admin":
        return {"owner_scope_type": "platform", "organization_id": None,
                "location_id": None, "department_id": None}
    if role == "organization_admin":
        return {"owner_scope_type": "organization",
                "organization_id": principal["organization_id"],
                "location_id": None, "department_id": None}
    return {"owner_scope_type": "location",
            "organization_id": principal["organization_id"],
            "location_id": principal["location_id"], "department_id": None}


def _in_scope(principal: dict, component: dict) -> bool:
    if principal["role_key"] == "super_admin":
        return True
    expected = _owner_scope(principal)
    return all(component.get(key) == value for key, value in expected.items())


def _walk_forbidden(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).strip().lower() in FORBIDDEN_KEYS:
                return True
            if _walk_forbidden(child):
                return True
    elif isinstance(value, list):
        return any(_walk_forbidden(item) for item in value)
    return False


def _validate_manifest(manifest: dict) -> tuple[str | None, str | None]:
    if not isinstance(manifest, dict) or set(manifest) - MANIFEST_KEYS:
        return None, "unknown_or_invalid_manifest_fields"
    if _walk_forbidden(manifest):
        return None, "forbidden_executable_or_secret_field"
    if manifest.get("manifest_version") != DCR_SCHEMA_VERSION:
        return None, "unsupported_manifest_version"
    component = manifest.get("component")
    version = manifest.get("version")
    if not isinstance(component, dict) or set(component) - COMPONENT_KEYS:
        return None, "invalid_component_descriptor"
    if not isinstance(version, dict) or set(version) - VERSION_KEYS:
        return None, "invalid_version_descriptor"
    key = str(component.get("key") or "")
    kind = str(component.get("type") or "")
    name = str(component.get("display_name") or "")
    number = str(version.get("number") or "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,79}", key):
        return None, "invalid_component_key"
    if kind not in COMPONENT_TYPES or not 2 <= len(name) <= 120:
        return None, "invalid_component_metadata"
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.+-]{0,39}", number):
        return None, "invalid_version_number"
    scope = manifest.get("scope")
    if (not isinstance(scope, dict) or set(scope) - {"requested_type"}
            or scope.get("requested_type") not in {"platform", "organization", "location", "department"}):
        return None, "invalid_requested_scope"
    if manifest.get("dependencies", []) != []:
        return None, "unresolved_dependencies_not_supported"
    if not isinstance(manifest.get("capabilities", []), list) or manifest.get("capabilities", []) != []:
        return None, "capabilities_not_allowlisted"
    if not isinstance(manifest.get("permissions", []), list) or manifest.get("permissions", []) != []:
        return None, "permissions_not_allowlisted"
    if not isinstance(manifest.get("configuration", {}), dict):
        return None, "invalid_configuration"
    encoded = _canonical(manifest).encode("utf-8")
    if len(encoded) > MAX_MANIFEST_BYTES:
        return None, "manifest_too_large"
    return _digest(manifest), None


def _component_row(conn, component_id: str):
    row = conn.execute("SELECT * FROM dcr_components WHERE component_id=?", (component_id,)).fetchone()
    return dict(row) if row else None


def _version_row(conn, version_id: str):
    row = conn.execute(
        """SELECT v.*,c.component_key,c.component_type,c.owner_scope_type,
                  c.organization_id,c.location_id,c.department_id,c.created_by AS component_creator
           FROM dcr_component_versions v JOIN dcr_components c ON c.component_id=v.component_id
           WHERE v.version_id=?""", (version_id,)
    ).fetchone()
    return dict(row) if row else None


def _lifecycle(conn, version_id: str, previous: str | None, new: str,
               actor_id: str, reason: str, evidence: str | None = None):
    conn.execute(
        """INSERT INTO dcr_lifecycle_events(
           event_id,version_id,previous_state,new_state,actor_user_id,reason_code,evidence_sha256,created_at
           ) VALUES(?,?,?,?,?,?,?,?)""",
        (uuid.uuid4().hex, version_id, previous, new, actor_id, reason, evidence, _now()),
    )


@dcr.get("/overview")
def overview():
    conn, error = _open_or_503()
    if error:
        return error
    with _transaction(conn):
        principal = g.dcr_principal
        if principal["role_key"] == "super_admin":
            rows = conn.execute(
                "SELECT lifecycle_state,COUNT(*) AS total FROM dcr_component_versions GROUP BY lifecycle_state"
            ).fetchall()
        else:
            scope = _owner_scope(principal)
            rows = conn.execute(
                """SELECT v.lifecycle_state,COUNT(*) AS total
                   FROM dcr_component_versions v JOIN dcr_components c ON c.component_id=v.component_id
                   WHERE c.organization_id=? AND (? IS NULL OR c.location_id=?)
                   GROUP BY v.lifecycle_state""",
                (scope["organization_id"], scope["location_id"], scope["location_id"]),
            ).fetchall()
        _append_audit(conn, "registry_overview_read", "allow", "scope_read", principal)
        return jsonify(schema_version=DCR_SCHEMA_VERSION,
                       states={row["lifecycle_state"]: row["total"] for row in rows},
                       operational_execution_enabled=False)


@dcr.route("/components", methods=["GET", "POST"])
def components():
    conn, error = _open_or_503()
    if error:
        return error
    principal = g.dcr_principal
    with _transaction(conn):
        if request.method == "GET":
            if principal["role_key"] == "super_admin":
                rows = conn.execute(
                    "SELECT * FROM dcr_components ORDER BY created_at DESC LIMIT 500"
                ).fetchall()
            else:
                scope = _owner_scope(principal)
                rows = conn.execute(
                    """SELECT * FROM dcr_components WHERE organization_id=?
                       AND (? IS NULL OR location_id=?) ORDER BY created_at DESC LIMIT 500""",
                    (scope["organization_id"], scope["location_id"], scope["location_id"]),
                ).fetchall()
            _append_audit(conn, "components_list", "allow", "scope_read", principal)
            return jsonify(components=[dict(row) for row in rows])
        data = request.get_json(silent=True) or {}
        manifest = data.get("manifest")
        digest, reason = _validate_manifest(manifest)
        if reason:
            _append_audit(conn, "component_create", "deny", reason, principal)
            return jsonify(error="ملف Manifest غير صالح.", code=reason), 400
        descriptor = manifest["component"]
        scope = _owner_scope(principal)
        if manifest["scope"]["requested_type"] != scope["owner_scope_type"]:
            _append_audit(conn, "component_create", "deny", "requested_scope_mismatch", principal)
            return jsonify(error="نوع النطاق المطلوب لا يطابق نطاق الجلسة.", code="requested_scope_mismatch"), 403
        component_id = uuid.uuid4().hex
        stamp = _now()
        try:
            conn.execute(
                """INSERT INTO dcr_components(
                   component_id,component_key,component_type,display_name,description,
                   owner_scope_type,organization_id,location_id,department_id,created_by,
                   status,created_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,'pending',?,?)""",
                (component_id, descriptor["key"], descriptor["type"],
                 str(descriptor["display_name"]).strip(),
                 str(descriptor.get("description") or "")[:2000],
                 scope["owner_scope_type"], scope["organization_id"], scope["location_id"],
                 scope["department_id"], principal["id"], stamp, stamp),
            )
        except sqlite3.IntegrityError:
            _append_audit(conn, "component_create", "deny", "duplicate_component_key", principal)
            return jsonify(error="يوجد مكون بهذا المفتاح داخل النطاق.", code="component_conflict"), 409
        _append_audit(conn, "component_create", "allow", "created_pending", principal, component_id)
        return jsonify(component_id=component_id, status="pending",
                       owner_scope=scope, manifest_sha256=digest,
                       operational=False), 201


@dcr.get("/components/<component_id>")
def component_detail(component_id: str):
    conn, error = _open_or_503()
    if error:
        return error
    principal = g.dcr_principal
    with _transaction(conn):
        component = _component_row(conn, component_id)
        if not component:
            _append_audit(conn, "component_read", "deny", "not_found", principal, component_id)
            return jsonify(error="المكون غير موجود.", code="not_found"), 404
        if not _in_scope(principal, component):
            _append_audit(conn, "component_read", "deny", "scope_forbidden", principal, component_id)
            return jsonify(error="خارج نطاق الملكية المصرح به.", code="scope_forbidden"), 403
        versions = conn.execute(
            """SELECT version_id,version_number,manifest_sha256,lifecycle_state,created_at
               FROM dcr_component_versions WHERE component_id=? ORDER BY created_at DESC""",
            (component_id,),
        ).fetchall()
        _append_audit(conn, "component_read", "allow", "scope_read", principal, component_id)
        return jsonify(component=component, versions=[dict(row) for row in versions])


@dcr.post("/components/<component_id>/versions")
def upload_version(component_id: str):
    conn, error = _open_or_503()
    if error:
        return error
    principal = g.dcr_principal
    with _transaction(conn):
        component = _component_row(conn, component_id)
        if not component:
            _append_audit(conn, "version_upload", "deny", "not_found", principal, component_id)
            return jsonify(error="المكون غير موجود.", code="not_found"), 404
        if not _in_scope(principal, component):
            _append_audit(conn, "version_upload", "deny", "scope_forbidden", principal, component_id)
            return jsonify(error="خارج نطاق الملكية المصرح به.", code="scope_forbidden"), 403
        data = request.get_json(silent=True) or {}
        manifest = data.get("manifest")
        digest, reason = _validate_manifest(manifest)
        if reason:
            _append_audit(conn, "version_upload", "deny", reason, principal, component_id)
            return jsonify(error="ملف Manifest غير صالح.", code=reason), 400
        descriptor = manifest["component"]
        if (descriptor["key"] != component["component_key"]
                or descriptor["type"] != component["component_type"]
                or manifest["scope"]["requested_type"] != component["owner_scope_type"]):
            _append_audit(conn, "version_upload", "deny", "component_identity_or_scope_mismatch", principal, component_id)
            return jsonify(error="بيانات Manifest لا تطابق هوية المكون.", code="component_identity_or_scope_mismatch"), 409
        version_id, artifact_id = uuid.uuid4().hex, uuid.uuid4().hex
        stamp, payload = _now(), _canonical(manifest)
        try:
            conn.execute(
                """INSERT INTO dcr_component_versions(
                   version_id,component_id,version_number,manifest_version,manifest_sha256,
                   manifest_json,lifecycle_state,created_by,created_at
                   ) VALUES(?,?,?,?,?,?,'quarantined',?,?)""",
                (version_id, component_id, manifest["version"]["number"],
                 manifest["manifest_version"], digest, payload, principal["id"], stamp),
            )
        except sqlite3.IntegrityError:
            _append_audit(conn, "version_upload", "deny", "duplicate_version", principal, component_id)
            return jsonify(error="رقم الإصدار مستخدم بالفعل.", code="version_conflict"), 409
        conn.execute(
            """INSERT INTO dcr_artifacts(
               artifact_id,version_id,artifact_sha256,media_type,size_bytes,artifact_json,storage_state,created_at
               ) VALUES(?,?,?,'application/json',? ,?,'quarantined',?)""",
            (artifact_id, version_id, digest, len(payload.encode("utf-8")), payload, stamp),
        )
        _lifecycle(conn, version_id, None, "quarantined", principal["id"], "artifact_quarantined", digest)
        _append_audit(conn, "version_upload", "allow", "quarantined_non_executable",
                      principal, component_id, version_id, digest)
        return jsonify(version_id=version_id, artifact_sha256=digest,
                       state="quarantined", operational=False), 201


@dcr.post("/versions/<version_id>/validate")
def validate_version(version_id: str):
    conn, error = _open_or_503()
    if error:
        return error
    principal = g.dcr_principal
    with _transaction(conn):
        version = _version_row(conn, version_id)
        if not version:
            _append_audit(conn, "version_validate", "deny", "not_found", principal, version_id=version_id)
            return jsonify(error="الإصدار غير موجود.", code="not_found"), 404
        if not _in_scope(principal, version):
            _append_audit(conn, "version_validate", "deny", "scope_forbidden", principal,
                          version["component_id"], version_id)
            return jsonify(error="خارج نطاق الملكية المصرح به.", code="scope_forbidden"), 403
        if version["lifecycle_state"] not in {"quarantined", "pending_validation", "rejected"}:
            _append_audit(conn, "version_validate", "deny", "invalid_lifecycle_state", principal,
                          version["component_id"], version_id)
            return jsonify(error="حالة الإصدار لا تسمح بإعادة التحقق.", code="invalid_lifecycle_state"), 409
        manifest = json.loads(version["manifest_json"])
        digest, reason = _validate_manifest(manifest)
        result = "PASS" if not reason and digest == version["manifest_sha256"] else "FAIL"
        reason = reason or ("digest_verified" if result == "PASS" else "manifest_digest_mismatch")
        run_id, stamp = uuid.uuid4().hex, _now()
        conn.execute(
            """INSERT INTO dcr_gate_runs(
               gate_run_id,version_id,gate_type,result,evidence_sha256,report_json,actor_user_id,created_at
               ) VALUES(?,?,'schema',?,?,?, ?,?)""",
            (run_id, version_id, result, digest if result == "PASS" else None,
             _canonical({"reason": reason, "executable_content_allowed": False}),
             principal["id"], stamp),
        )
        conn.execute(
            """INSERT INTO dcr_gate_runs(
               gate_run_id,version_id,gate_type,result,evidence_sha256,report_json,actor_user_id,created_at
               ) VALUES(?,?,'static_security',?,?,?, ?,?)""",
            (uuid.uuid4().hex, version_id, result, digest if result == "PASS" else None,
             _canonical({"reason": reason, "forbidden_fields_checked": True}),
             principal["id"], stamp),
        )
        new_state = "testing" if result == "PASS" else "rejected"
        conn.execute(
            "UPDATE dcr_component_versions SET lifecycle_state=? WHERE version_id=?",
            (new_state, version_id),
        )
        _lifecycle(conn, version_id, version["lifecycle_state"], new_state,
                   principal["id"], reason, digest if result == "PASS" else None)
        _append_audit(conn, "version_validate", "allow" if result == "PASS" else "failure",
                      reason, principal, version["component_id"], version_id,
                      digest if result == "PASS" else None)
        return jsonify(version_id=version_id, result=result, state=new_state,
                       acceptance_gate="BLOCKED",
                       operational=False), 200 if result == "PASS" else 422


@dcr.post("/versions/<version_id>/approval")
def approve_version(version_id: str):
    conn, error = _open_or_503()
    if error:
        return error
    principal = g.dcr_principal
    with _transaction(conn):
        version = _version_row(conn, version_id)
        if not version:
            _append_audit(conn, "version_approval", "deny", "not_found", principal, version_id=version_id)
            return jsonify(error="الإصدار غير موجود.", code="not_found"), 404
        if principal["role_key"] != "super_admin":
            _append_audit(conn, "version_approval", "deny", "super_admin_required", principal,
                          version["component_id"], version_id)
            return jsonify(error="اعتماد DCR يتطلب Super Admin.", code="approval_forbidden"), 403
        if version["created_by"] == principal["id"]:
            _append_audit(conn, "version_approval", "deny", "uploader_cannot_approve", principal,
                          version["component_id"], version_id)
            return jsonify(error="لا يجوز لرافع الإصدار اعتماد الإصدار نفسه.", code="separation_of_duties"), 403
        gates = conn.execute(
            """SELECT gate_type,result FROM dcr_gate_runs WHERE version_id=?
               AND gate_type IN ('schema','static_security','acceptance') ORDER BY created_at,rowid""",
            (version_id,),
        ).fetchall()
        latest = {}
        for gate in gates:
            latest[gate["gate_type"]] = gate["result"]
        if version["lifecycle_state"] != "testing" or any(
            latest.get(name) != "PASS" for name in ("schema", "static_security", "acceptance")
        ):
            _append_audit(conn, "version_approval", "deny", "mandatory_gates_incomplete", principal,
                          version["component_id"], version_id)
            return jsonify(error="بوابات التحقق والقبول الإلزامية غير مكتملة.", code="gates_incomplete",
                           required={"schema": "PASS", "static_security": "PASS", "acceptance": "PASS"}), 409
        stamp = _now()
        conn.execute(
            """INSERT INTO dcr_gate_runs(
               gate_run_id,version_id,gate_type,result,evidence_sha256,report_json,actor_user_id,created_at
               ) VALUES(?,?,'approval','PASS',?,?,?,?)""",
            (uuid.uuid4().hex, version_id, version["manifest_sha256"],
             _canonical({"approver": principal["id"]}), principal["id"], stamp),
        )
        conn.execute(
            "UPDATE dcr_component_versions SET lifecycle_state='approved' WHERE version_id=?",
            (version_id,),
        )
        _lifecycle(conn, version_id, "testing", "approved", principal["id"],
                   "independent_approval", version["manifest_sha256"])
        _append_audit(conn, "version_approval", "allow", "approved_not_activated", principal,
                      version["component_id"], version_id, version["manifest_sha256"])
        return jsonify(version_id=version_id, state="approved", operational=False), 200


@dcr.post("/versions/<version_id>/activation")
def activate_version(version_id: str):
    conn, error = _open_or_503()
    if error:
        return error
    principal = g.dcr_principal
    with _transaction(conn):
        version = _version_row(conn, version_id)
        if not version:
            _append_audit(conn, "version_activation", "deny", "not_found", principal, version_id=version_id)
            return jsonify(error="الإصدار غير موجود.", code="not_found"), 404
        if principal["role_key"] != "super_admin":
            _append_audit(conn, "version_activation", "deny", "super_admin_required", principal,
                          version["component_id"], version_id)
            return jsonify(error="التفعيل يتطلب Super Admin.", code="activation_forbidden"), 403
        data = request.get_json(silent=True) or {}
        approval = conn.execute(
            """SELECT 1 FROM dcr_gate_runs WHERE version_id=? AND gate_type='approval'
               AND result='PASS' AND evidence_sha256=? LIMIT 1""",
            (version_id, version["manifest_sha256"]),
        ).fetchone()
        artifact = conn.execute(
            "SELECT artifact_sha256,artifact_json FROM dcr_artifacts WHERE version_id=?",
            (version_id,),
        ).fetchone()
        actual_digest = hashlib.sha256(artifact["artifact_json"].encode("utf-8")).hexdigest() if artifact else ""
        gates = conn.execute(
            """SELECT gate_type,result FROM dcr_gate_runs WHERE version_id=?
               AND gate_type IN ('schema','static_security','acceptance')""",
            (version_id,),
        ).fetchall()
        latest = {row["gate_type"]: row["result"] for row in gates}
        ready = (
            data.get("confirm") is True and version["lifecycle_state"] == "approved"
            and approval is not None and artifact is not None
            and artifact["artifact_sha256"] == actual_digest == version["manifest_sha256"]
            and all(latest.get(name) == "PASS" for name in ("schema", "static_security", "acceptance"))
        )
        if not ready:
            _append_audit(conn, "version_activation", "deny", "activation_gates_or_digest_invalid",
                          principal, version["component_id"], version_id)
            return jsonify(error="شروط التفعيل أو بصمة الملف غير مكتملة.", code="activation_blocked"), 409
        stamp = _now()
        conn.execute(
            "UPDATE dcr_component_versions SET lifecycle_state='active' WHERE version_id=?",
            (version_id,),
        )
        conn.execute(
            "UPDATE dcr_components SET status='active',updated_at=? WHERE component_id=?",
            (stamp, version["component_id"]),
        )
        conn.execute(
            """INSERT INTO dcr_gate_runs(
               gate_run_id,version_id,gate_type,result,evidence_sha256,report_json,actor_user_id,created_at
               ) VALUES(?,?,'activation','PASS',?,?,?,?)""",
            (uuid.uuid4().hex, version_id, version["manifest_sha256"],
             _canonical({"explicit_confirmation": True, "runtime_execution": False}),
             principal["id"], stamp),
        )
        _lifecycle(conn, version_id, "approved", "active", principal["id"],
                   "explicit_activation_runtime_disabled", version["manifest_sha256"])
        _append_audit(conn, "version_activation", "allow", "activated_as_non_executable_registry_record",
                      principal, version["component_id"], version_id, version["manifest_sha256"])
        return jsonify(version_id=version_id, state="active",
                       operational=False, runtime_execution_enabled=False), 200


def record_acceptance_gate(db_path: str, version_id: str, result: str,
                           evidence_sha256: str, report: dict,
                           actor_user_id: str) -> None:
    """Trusted CI hook; only synthetic acceptance evidence may satisfy the gate."""
    if (result != "PASS" or not re.fullmatch(r"[a-f0-9]{64}", str(evidence_sha256))
            or not isinstance(report, dict) or report.get("synthetic") is not True
            or report.get("production_data") is not False):
        raise ValueError("Acceptance evidence must be a completed synthetic-only PASS with SHA-256")
    if not Path(db_path).is_file():
        raise RuntimeError("Dedicated DCR database is unavailable")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        stamp = _now()
        conn.execute(
            """INSERT INTO dcr_gate_runs(
               gate_run_id,version_id,gate_type,result,evidence_sha256,report_json,actor_user_id,created_at
               ) VALUES(?,?,'acceptance','PASS',?,?,?,?)""",
            (uuid.uuid4().hex, version_id, evidence_sha256, _canonical(report),
             actor_user_id, stamp),
        )
        component = conn.execute(
            "SELECT component_id FROM dcr_component_versions WHERE version_id=?",
            (version_id,),
        ).fetchone()
        if not component:
            raise ValueError("Unknown DCR version")
        previous_row = conn.execute(
            "SELECT event_hash FROM dcr_audit_events ORDER BY event_timestamp DESC,rowid DESC LIMIT 1"
        ).fetchone()
        previous = previous_row[0] if previous_row else None
        event = {
            "audit_id": uuid.uuid4().hex, "event_timestamp": stamp,
            "correlation_id": "synthetic-ci-" + uuid.uuid4().hex,
            "actor_user_id": actor_user_id, "effective_role": "ci",
            "organization_id": None, "location_id": None, "department_id": None,
            "component_id": component[0], "version_id": version_id,
            "action": "acceptance_gate_recorded", "decision": "allow",
            "reason_code": "synthetic_acceptance_pass", "evidence_sha256": evidence_sha256,
            "previous_event_hash": previous,
        }
        event_hash = hashlib.sha256(
            ((previous or "") + _canonical(event)).encode("utf-8")
        ).hexdigest()
        conn.execute(
            """INSERT INTO dcr_audit_events(
               audit_id,event_timestamp,correlation_id,actor_user_id,effective_role,
               organization_id,location_id,department_id,component_id,version_id,
               action,decision,reason_code,evidence_sha256,previous_event_hash,event_hash
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            tuple(event[key] for key in (
                "audit_id", "event_timestamp", "correlation_id", "actor_user_id",
                "effective_role", "organization_id", "location_id", "department_id",
                "component_id", "version_id", "action", "decision", "reason_code",
                "evidence_sha256", "previous_event_hash",
            )) + (event_hash,),
        )
        conn.commit()
    finally:
        conn.close()


def register_dcr(app) -> None:
    """Register routes only; deliberately do not create/open the registry schema."""
    configured = os.environ.get("MINTORA_DCR_DB_PATH", "").strip()
    app.config["MINTORA_DCR_DB_PATH"] = configured or None
    register_admin_sessions(app)
    app.register_blueprint(dcr)
