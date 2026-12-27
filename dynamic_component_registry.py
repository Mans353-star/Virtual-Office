"""RBAC-admin-session protected API for the authoritative six-table DCR schema.

Runtime never creates tables, runs migrations, executes uploaded content, or opens a
legacy route. DCR must point at a pre-provisioned dedicated database. Test/Staging
provisioning is explicit and isolated in dcr_schema.py.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, current_app, g, has_request_context, jsonify, request, session

from admin_session import current_admin_principal, register_admin_sessions
from dcr_schema import validate_dcr_schema

dcr = Blueprint("dynamic_component_registry", __name__, url_prefix="/api/v2/admin/dcr")
COMPONENT_TYPES = {"office", "logic", "tool", "skill"}
ALLOWED_AUDIT_ACTIONS = {"create", "update", "activate", "block", "legacy_denied"}
FORBIDDEN_KEYS = {
    "python", "python_code", "javascript", "javascript_code", "shell", "shell_command",
    "command", "exec", "eval", "dynamic_import", "raw_sql", "sql", "filesystem_path",
    "arbitrary_url", "url", "environment_variables", "credentials", "secret",
    "secret_values", "binary", "executable",
}
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?$")
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
MAX_MANIFEST_BYTES = 262144


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _protected_paths():
    config = current_app.config
    return [
        config.get("MINTORA_RBAC_DB_PATH"),
        config.get("PLATFORM_ADMIN_DB_PATH"),
        config.get("MINTORA_TENANT_REGISTRY_PATH"),
        config.get("TENANT_REGISTRY_PATH"),
        config.get("DB_PATH"),
        os.environ.get("MINTORA_LEGACY_DB_PATH"),
        os.environ.get("MINTORA_PRODUCTION_DB_PATH"),
        os.environ.get("MINTORA_DB_PATH"),
    ]


def _connect_path(path: str, protected_paths=()):
    if not path:
        raise RuntimeError("dcr_database_unconfigured")
    target = Path(path).expanduser().resolve()
    if not target.is_file():
        raise RuntimeError("dcr_database_not_preprovisioned")
    if any(item and target == Path(item).expanduser().resolve() for item in protected_paths):
        raise RuntimeError("dcr_database_must_be_dedicated")
    conn = sqlite3.connect(f"file:{target}?mode=rw", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    validate_dcr_schema(conn)
    return conn


def _connect():
    return _connect_path(
        current_app.config.get("MINTORA_DCR_DB_PATH"),
        _protected_paths(),
    )


@contextmanager
def _transaction(conn):
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _append_audit(
    conn, action: str, actor_id: str, actor_role: str, operation: str,
    decision: str = "allow", reason: str = "ok", component_id: str | None = None,
    metadata: dict | None = None, channel: str = "admin_platform",
):
    if action not in ALLOWED_AUDIT_ACTIONS:
        raise ValueError("unsupported_dcr_audit_action")
    payload = {
        "operation": operation,
        "decision": decision,
        "reason": reason,
        **(metadata or {}),
    }
    encoded = _canonical(payload)
    if len(encoded.encode("utf-8")) > 16384:
        raise ValueError("dcr_audit_metadata_too_large")
    conn.execute(
        """INSERT INTO component_audit_logs(
           id,component_id,action,actor_id,actor_role,channel,metadata_json,created_at
           ) VALUES(?,?,?,?,?,?,?,?)""",
        (uuid.uuid4().hex, component_id, action, actor_id or "anonymous",
         actor_role or "anonymous", channel, encoded, _now()),
    )
    if has_request_context():
        g.dcr_audit_written = True


def _audit_denial(reason: str, operation: str = "access", component_id=None):
    try:
        with _transaction(_connect()) as conn:
            _append_audit(
                conn, "update", "anonymous", "anonymous", operation,
                decision="deny", reason=reason, component_id=component_id,
            )
            if has_request_context():
                g.dcr_audit_written = True
    except (sqlite3.Error, RuntimeError, ValueError):
        current_app.logger.exception("DCR denial audit failed; request rejected fail-closed")
        return jsonify(error="تعذر تسجيل حدث التدقيق؛ تم إيقاف الطلب.", code="dcr_audit_unavailable"), 503
    return None


@dcr.before_request
def _require_admin_session():
    if request.method == "OPTIONS":
        return None
    principal, error = current_admin_principal()
    if not principal:
        failed = _audit_denial(error or "admin_session_invalid")
        if failed:
            return failed
        status = 403 if error == "admin_csrf_failed" or session.get("mintora_rbac_authenticated") or session.get("mintora_authenticated") else 401
        return jsonify(error="جلسة الإدارة غير صالحة أو غير موجودة.", code=error or "admin_session_required"), status
    if principal.get("role_key") not in {"super_admin", "security_reviewer", "auditor"}:
        failed = _audit_denial("admin_role_not_allowed", component_id=None)
        if failed:
            return failed
        return jsonify(error="الدور الإداري غير مصرح له.", code="admin_role_forbidden"), 403
    g.dcr_principal = principal
    return None


@dcr.after_request
def _audit_unrecorded_denial(response):
    if response.status_code < 400 or getattr(g, "dcr_audit_written", False):
        return response
    try:
        payload = response.get_json(silent=True) or {}
        with _transaction(_connect()) as conn:
            _append_audit(
                conn, "update",
                getattr(g, "dcr_principal", {}).get("id", "anonymous"),
                getattr(g, "dcr_principal", {}).get("role_key", "anonymous"),
                request.endpoint or "registry_denial",
                decision="deny",
                reason=str(payload.get("code") or "request_denied")[:160],
                metadata={"http_status": response.status_code, "path": request.path, "method": request.method},
            )
        g.dcr_audit_written = True
        return response
    except (sqlite3.Error, RuntimeError, ValueError):
        current_app.logger.exception("DCR refusal could not be audited; response failed closed")
        failed = jsonify(error="تعذر تسجيل الرفض في سجل التدقيق؛ تم إيقاف الطلب.", code="dcr_audit_unavailable")
        failed.status_code = 503
        return failed


def _role_required(*roles):
    principal = g.dcr_principal
    if principal.get("role_key") in roles:
        return None
    failed = _audit_denial(
        "role_permission_denied",
        operation=request.endpoint or "registry_operation",
    )
    if failed:
        return failed
    return jsonify(error="الصلاحية غير كافية لتنفيذ العملية.", code="role_permission_denied"), 403


def _manifest_forbidden(value) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).strip().lower() in FORBIDDEN_KEYS or _manifest_forbidden(item):
                return True
    elif isinstance(value, list):
        return any(_manifest_forbidden(item) for item in value)
    return False


def _validate_manifest(manifest):
    if not isinstance(manifest, dict):
        return None, None, None, "manifest_must_be_object"
    allowed = {
        "manifest_version", "component", "version", "dependencies",
        "capabilities", "permissions", "configuration", "acceptance",
    }
    if set(manifest) - allowed or not allowed.issubset(manifest):
        return None, None, None, "manifest_keys_invalid"
    if _manifest_forbidden(manifest):
        return None, None, None, "manifest_contains_executable_or_secret_content"
    component = manifest.get("component")
    version = manifest.get("version")
    if not isinstance(component, dict) or set(component) - {"slug", "type", "ui_display_name", "description"}:
        return None, None, None, "manifest_component_invalid"
    if not SLUG_RE.fullmatch(str(component.get("slug") or "")):
        return None, None, None, "manifest_component_slug_invalid"
    if component.get("type") not in COMPONENT_TYPES:
        return None, None, None, "manifest_component_type_invalid"
    if not str(component.get("ui_display_name") or "").strip():
        return None, None, None, "manifest_display_name_required"
    if not isinstance(version, dict) or set(version) - {"number"}:
        return None, None, None, "manifest_version_invalid"
    if not VERSION_RE.fullmatch(str(version.get("number") or "")):
        return None, None, None, "manifest_semver_invalid"
    if not isinstance(manifest.get("dependencies"), list) or len(manifest["dependencies"]) > 64:
        return None, None, None, "manifest_dependencies_invalid"
    for dependency in manifest["dependencies"]:
        if not isinstance(dependency, dict) or set(dependency) - {"slug", "min_version", "required"}:
            return None, None, None, "manifest_dependency_invalid"
        if not SLUG_RE.fullmatch(str(dependency.get("slug") or "")):
            return None, None, None, "manifest_dependency_slug_invalid"
        if "required" in dependency and not isinstance(dependency["required"], bool):
            return None, None, None, "manifest_dependency_required_invalid"
    for key in ("capabilities", "permissions"):
        if not isinstance(manifest.get(key), list) or any(not isinstance(x, str) or len(x) > 128 for x in manifest[key]):
            return None, None, None, "manifest_allowlist_invalid"
    if not isinstance(manifest.get("configuration"), dict) or not isinstance(manifest.get("acceptance"), dict):
        return None, None, None, "manifest_configuration_invalid"
    payload = _canonical(manifest)
    if len(payload.encode("utf-8")) > MAX_MANIFEST_BYTES:
        return None, None, None, "manifest_too_large"
    return manifest, payload, _sha256(payload), None


def _component(conn, component_id):
    row = conn.execute("SELECT * FROM registry_components WHERE id=?", (component_id,)).fetchone()
    return dict(row) if row else None


def _version(conn, version_id):
    row = conn.execute(
        """SELECT v.*,c.slug,c.component_type,c.status AS component_status,
                  c.adr_id,c.active_version_id
           FROM component_versions v JOIN registry_components c ON c.id=v.component_id
           WHERE v.id=?""",
        (version_id,),
    ).fetchone()
    return dict(row) if row else None


def _public_component(row, role):
    masked = bool(row["ui_masked"])
    return {
        "id": row["id"],
        "slug": row["slug"] if role == "super_admin" else None,
        "component_type": row["component_type"],
        "status": row["status"],
        "display_name": "مكوّن مخفي" if masked else row["ui_display_name"],
        "ui_masked": masked,
        "legacy_path_blocked": bool(row["legacy_path_blocked"]),
        "active_version_id": row["active_version_id"],
        "adr_id": row["adr_id"],
    }


def _latest_gate(conn, version_id):
    row = conn.execute(
        """SELECT * FROM component_test_gates
           WHERE version_id=? ORDER BY evaluated_at DESC,id DESC LIMIT 1""",
        (version_id,),
    ).fetchone()
    return dict(row) if row else None


def _gate_evidence(conn, component_id, gate_id):
    rows = conn.execute(
        """SELECT metadata_json FROM component_audit_logs
           WHERE component_id=? AND action='update'
           ORDER BY created_at DESC,id DESC LIMIT 100""",
        (component_id,),
    ).fetchall()
    for row in rows:
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        if metadata.get("operation") == "test_gate" and metadata.get("gate_id") == gate_id:
            return metadata
    return None


def _would_cycle(conn, parent_id, dependency_id):
    pending, visited = [dependency_id], set()
    while pending:
        current = pending.pop()
        if current == parent_id:
            return True
        if current in visited:
            continue
        visited.add(current)
        pending.extend(
            row[0] for row in conn.execute(
                "SELECT dependency_id FROM component_dependencies WHERE parent_id=?",
                (current,),
            ).fetchall()
        )
    return False


@dcr.get("/overview")
def overview():
    try:
        with _transaction(_connect()) as conn:
            counts = {
                row["status"]: row["total"]
                for row in conn.execute(
                    "SELECT status,COUNT(*) AS total FROM registry_components GROUP BY status"
                ).fetchall()
            }
            return jsonify(
                schema_version="1.0",
                components=counts,
                legacy_routes_opened=0,
                executable_uploads_allowed=False,
            )
    except (sqlite3.Error, RuntimeError):
        return jsonify(error="قاعدة Registry غير متاحة أو مخططها غير مطابق.", code="dcr_schema_unavailable"), 503


@dcr.route("/components", methods=["GET", "POST"])
def components():
    role = g.dcr_principal["role_key"]
    if request.method == "POST":
        denied = _role_required("super_admin")
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        if "role" in data or "actor_id" in data or "actor_role" in data:
            return jsonify(error="هوية المنفذ والصلاحية تؤخذان من الجلسة الموثقة فقط.", code="identity_claims_forbidden"), 400
        slug = str(data.get("slug") or "").strip().lower()
        component_type = data.get("component_type")
        display_name = str(data.get("ui_display_name") or "").strip()
        if not SLUG_RE.fullmatch(slug) or component_type not in COMPONENT_TYPES or not display_name:
            return jsonify(error="بيانات المكون غير صالحة.", code="component_invalid"), 400
        component_id = uuid.uuid4().hex
        try:
            with _transaction(_connect()) as conn:
                conn.execute(
                    """INSERT INTO registry_components(
                       id,slug,component_type,status,registration_channel,legacy_path_blocked,
                       ui_display_name,ui_masked
                       ) VALUES(?,?,?,'draft','admin_platform',1,?,1)""",
                    (component_id, slug, component_type, display_name[:160]),
                )
                _append_audit(
                    conn, "create", g.dcr_principal["id"], role, "component_create",
                    component_id=component_id,
                    metadata={"slug": slug, "component_type": component_type, "legacy_path_blocked": True},
                )
                return jsonify(component_id=component_id, status="draft",
                               legacy_path_blocked=True, operational=False), 201
        except sqlite3.IntegrityError:
            return jsonify(error="يوجد مكون بهذا المفتاح بالفعل.", code="component_conflict"), 409
        except (sqlite3.Error, RuntimeError, ValueError):
            current_app.logger.exception("DCR component creation failed")
            return jsonify(error="تعذر تسجيل الحدث بأمان.", code="dcr_write_failed"), 503
    try:
        with _transaction(_connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM registry_components ORDER BY slug"
            ).fetchall()
            return jsonify(components=[_public_component(dict(row), role) for row in rows])
    except (sqlite3.Error, RuntimeError):
        return jsonify(error="قاعدة Registry غير متاحة.", code="dcr_schema_unavailable"), 503


@dcr.get("/components/<component_id>")
def component_detail(component_id):
    try:
        with _transaction(_connect()) as conn:
            component = _component(conn, component_id)
            if not component:
                return jsonify(error="المكون غير موجود.", code="not_found"), 404
            versions = conn.execute(
                """SELECT id,version,schema_format,checksum_sha256,is_rollback_target,created_by,created_at
                   FROM component_versions WHERE component_id=? ORDER BY created_at DESC,id DESC""",
                (component_id,),
            ).fetchall()
            dependencies = conn.execute(
                """SELECT d.dependency_id,d.min_version,d.is_required,c.slug,c.component_type,c.status
                   FROM component_dependencies d JOIN registry_components c ON c.id=d.dependency_id
                   WHERE d.parent_id=? ORDER BY c.slug""",
                (component_id,),
            ).fetchall()
            return jsonify(
                component=_public_component(component, g.dcr_principal["role_key"]),
                versions=[dict(row) for row in versions],
                dependencies=[dict(row) for row in dependencies],
            )
    except (sqlite3.Error, RuntimeError):
        return jsonify(error="قاعدة Registry غير متاحة.", code="dcr_schema_unavailable"), 503


@dcr.patch("/components/<component_id>")
def update_component(component_id):
    denied = _role_required("super_admin")
    if denied:
        return denied
    data = request.get_json(silent=True) or {}
    if set(data) - {"ui_display_name", "ui_masked", "status"}:
        return jsonify(error="حقول التحديث غير مسموحة.", code="component_update_fields_invalid"), 400
    if data.get("status") not in {None, "draft", "testing", "deprecated"}:
        return jsonify(error="لا يمكن تغيير حالة التفعيل أو الحظر عبر التحديث العام.", code="component_status_transition_invalid"), 422
    try:
        with _transaction(_connect()) as conn:
            row = _component(conn, component_id)
            if not row:
                return jsonify(error="المكون غير موجود.", code="not_found"), 404
            display = str(data.get("ui_display_name", row["ui_display_name"]) or "").strip()
            masked = int(bool(data.get("ui_masked", row["ui_masked"])))
            status = data.get("status") or row["status"]
            conn.execute(
                """UPDATE registry_components SET ui_display_name=?,ui_masked=?,status=?
                   WHERE id=?""",
                (display[:160], masked, status, component_id),
            )
            _append_audit(conn, "update", g.dcr_principal["id"], g.dcr_principal["role_key"],
                          "component_update", component_id=component_id,
                          metadata={"fields": sorted(data.keys()), "legacy_path_blocked": True})
            return jsonify(component_id=component_id, status=status, ui_masked=bool(masked))
    except (sqlite3.Error, RuntimeError, ValueError):
        current_app.logger.exception("DCR component update failed")
        return jsonify(error="تعذر تسجيل التحديث بأمان.", code="dcr_write_failed"), 503


@dcr.post("/components/<component_id>/versions")
def create_version(component_id):
    denied = _role_required("super_admin")
    if denied:
        return denied
    data = request.get_json(silent=True) or {}
    if "actor_id" in data or "actor_role" in data or "role" in data:
        return jsonify(error="هوية المنفذ والصلاحية تؤخذان من الجلسة الموثقة فقط.", code="identity_claims_forbidden"), 400
    manifest, payload, digest, error = _validate_manifest(data.get("manifest"))
    if error:
        return jsonify(error="ملف Manifest غير صالح.", code=error), 422
    try:
        with _transaction(_connect()) as conn:
            component = _component(conn, component_id)
            if not component:
                return jsonify(error="المكون غير موجود.", code="not_found"), 404
            if component["status"] in {"blocked", "deprecated"} or component["legacy_path_blocked"] != 1:
                return jsonify(error="المكون محظور أو خارج دورة التسجيل.", code="component_not_registerable"), 403
            descriptor = manifest["component"]
            if descriptor["slug"] != component["slug"] or descriptor["type"] != component["component_type"]:
                return jsonify(error="Manifest لا يطابق هوية المكون.", code="manifest_component_mismatch"), 409
            dependency_rows = []
            for dep in manifest["dependencies"]:
                found = conn.execute(
                    "SELECT id FROM registry_components WHERE slug=? AND status!='blocked'",
                    (dep["slug"],),
                ).fetchone()
                if not found or found["id"] == component_id:
                    return jsonify(error="تبعية مطلوبة غير موجودة أو غير صالحة.", code="dependency_unresolved"), 422
                if _would_cycle(conn, component_id, found["id"]):
                    return jsonify(error="التبعية تنشئ دورة غير مسموحة.", code="dependency_cycle"), 422
                dependency_rows.append((found["id"], dep.get("min_version"), int(dep.get("required", True))))
            current_dependencies = {
                (row["dependency_id"], row["min_version"], int(row["is_required"]))
                for row in conn.execute(
                    "SELECT dependency_id,min_version,is_required FROM component_dependencies WHERE parent_id=?",
                    (component_id,),
                ).fetchall()
            }
            requested_dependencies = set(dependency_rows)
            if current_dependencies and current_dependencies != requested_dependencies:
                return jsonify(error="المخطط المعتمد يربط التبعيات بالمكون لا بالإصدار؛ يلزم ثبات مجموعة التبعيات.", code="dependency_set_immutable"), 409
            version_id = uuid.uuid4().hex
            stamp = _now()
            conn.execute(
                """INSERT INTO component_versions(
                   id,component_id,version,schema_format,config_payload,checksum_sha256,
                   is_rollback_target,created_by,created_at
                   ) VALUES(?,?,?,'json',?,?,0,?,?)""",
                (version_id, component_id, manifest["version"]["number"], payload,
                 digest, g.dcr_principal["id"], stamp),
            )
            if not current_dependencies:
                for dependency_id, minimum, required in dependency_rows:
                    conn.execute(
                        """INSERT INTO component_dependencies(
                           id,parent_id,dependency_id,min_version,is_required
                           ) VALUES(?,?,?,?,?)""",
                        (uuid.uuid4().hex, component_id, dependency_id, minimum, required),
                    )
            if not component["active_version_id"]:
                conn.execute("UPDATE registry_components SET status='testing' WHERE id=?", (component_id,))
            _append_audit(
                conn, "create", g.dcr_principal["id"], g.dcr_principal["role_key"],
                "component_version_create", component_id=component_id,
                metadata={"version_id": version_id, "checksum_sha256": digest,
                          "schema_format": "json", "executable_content_allowed": False},
            )
            return jsonify(version_id=version_id, checksum_sha256=digest,
                           status="testing", operational=False), 201
    except sqlite3.IntegrityError:
        return jsonify(error="الإصدار موجود بالفعل أو يخالف قيدًا بنيويًا.", code="version_conflict"), 409
    except (sqlite3.Error, RuntimeError, ValueError):
        current_app.logger.exception("DCR version creation failed")
        return jsonify(error="تعذر حفظ الإصدار والتدقيق ذريًا.", code="dcr_write_failed"), 503


@dcr.get("/versions/<version_id>/gates")
def version_gates(version_id):
    try:
        with _transaction(_connect()) as conn:
            version = _version(conn, version_id)
            if not version:
                return jsonify(error="الإصدار غير موجود.", code="not_found"), 404
            gates = conn.execute(
                """SELECT id,unit_coverage_pct,static_checks_passed,security_scan_passed,
                          staging_test_passed,roadmap_triple_check,gate_status,evaluated_at
                   FROM component_test_gates WHERE version_id=? ORDER BY evaluated_at DESC,id DESC""",
                (version_id,),
            ).fetchall()
            return jsonify(version_id=version_id, gates=[dict(row) for row in gates])
    except (sqlite3.Error, RuntimeError):
        return jsonify(error="قاعدة Registry غير متاحة.", code="dcr_schema_unavailable"), 503


def gate_attestation_signature(payload: dict, secret: str | None = None) -> str:
    key = (secret or os.environ.get("MINTORA_DCR_GATE_SIGNING_SECRET", "")).encode("utf-8")
    if len(key) < 32:
        raise RuntimeError("dcr_gate_signing_secret_unavailable")
    return hmac.new(key, _canonical(payload).encode("utf-8"), hashlib.sha256).hexdigest()


def record_test_gate(db_path: str, payload: dict, signature: str, protected_paths=()) -> dict:
    """Trusted CI/Staging writer. A signed report is required; BLOCKED is never PASS."""
    required = {
        "version_id", "unit_coverage_pct", "static_checks_passed",
        "security_scan_passed", "staging_test_passed", "roadmap_triple_check",
        "checksum_sha256", "evaluated_at", "evaluator_id",
    }
    if not isinstance(payload, dict) or set(payload) != required:
        raise ValueError("dcr_gate_payload_invalid")
    if not SHA256_RE.fullmatch(str(payload["checksum_sha256"])):
        raise ValueError("dcr_gate_checksum_invalid")
    coverage = float(payload["unit_coverage_pct"])
    if not 0 <= coverage <= 100:
        raise ValueError("dcr_gate_coverage_invalid")
    for key in ("static_checks_passed", "security_scan_passed", "staging_test_passed", "roadmap_triple_check"):
        if not isinstance(payload[key], bool):
            raise ValueError("dcr_gate_boolean_invalid")
    expected = gate_attestation_signature(payload)
    if not hmac.compare_digest(expected, str(signature or "")):
        raise PermissionError("dcr_gate_attestation_invalid")
    passed = (
        coverage >= 80
        and payload["static_checks_passed"]
        and payload["security_scan_passed"]
        and payload["staging_test_passed"]
        and payload["roadmap_triple_check"]
    )
    gate_status = "passed" if passed else "failed"
    environment_protected = [
        os.environ.get(name) for name in (
            "MINTORA_RBAC_DB_PATH", "MINTORA_PLATFORM_ADMIN_DB_PATH",
            "MINTORA_TENANT_REGISTRY_PATH", "MINTORA_LEGACY_DB_PATH",
            "MINTORA_PRODUCTION_DB_PATH", "MINTORA_DB_PATH",
        ) if os.environ.get(name)
    ]
    with _transaction(_connect_path(db_path, [*protected_paths, *environment_protected])) as conn:
        version = _version(conn, payload["version_id"])
        if not version:
            raise ValueError("dcr_gate_version_not_found")
        actual = _sha256(version["config_payload"])
        if not hmac.compare_digest(actual, payload["checksum_sha256"]):
            gate_status = "failed"
        gate_id = uuid.uuid4().hex
        conn.execute(
            """INSERT INTO component_test_gates(
               id,version_id,unit_coverage_pct,static_checks_passed,security_scan_passed,
               staging_test_passed,roadmap_triple_check,gate_status,evaluated_at
               ) VALUES(?,?,?,?,?,?,?,?,?)""",
            (gate_id, payload["version_id"], coverage,
             int(payload["static_checks_passed"]), int(payload["security_scan_passed"]),
             int(payload["staging_test_passed"]), int(payload["roadmap_triple_check"]),
             gate_status, payload["evaluated_at"]),
        )
        _append_audit(
            conn, "update", str(payload["evaluator_id"]), "trusted_test_runner",
            "test_gate", component_id=version["component_id"],
            channel="staging_ci",
            metadata={"gate_id": gate_id, "version_id": payload["version_id"],
                      "gate_status": gate_status, "checksum_sha256": actual,
                      "reported_checksum_sha256": payload["checksum_sha256"],
                      "unit_coverage_pct": coverage},
        )
        return {"gate_id": gate_id, "gate_status": gate_status, "checksum_sha256": actual}


@dcr.post("/components/<component_id>/adr")
def create_adr(component_id):
    data = request.get_json(silent=True) or {}
    if "actor_id" in data or "actor_role" in data or "role" in data:
        return jsonify(error="هوية المنفذ والصلاحية تؤخذان من الجلسة الموثقة فقط.", code="identity_claims_forbidden"), 400
    decision = data.get("decision_status", "proposed")
    role = g.dcr_principal["role_key"]
    if decision == "proposed":
        denied = _role_required("super_admin", "security_reviewer")
    elif decision in {"accepted", "rejected", "superseded"}:
        denied = _role_required("super_admin")
    else:
        return jsonify(error="قرار ADR غير صالح.", code="adr_decision_invalid"), 400
    if denied:
        return denied
    adr_code = str(data.get("adr_code") or "").strip()
    rationale = str(data.get("rationale") or "").strip()
    if not adr_code or len(adr_code) > 80 or not rationale or len(rationale) > 8000:
        return jsonify(error="بيانات ADR غير صالحة.", code="adr_invalid"), 400
    try:
        with _transaction(_connect()) as conn:
            component = _component(conn, component_id)
            if not component:
                return jsonify(error="المكون غير موجود.", code="not_found"), 404
            latest_version = conn.execute(
                "SELECT created_by FROM component_versions WHERE component_id=? ORDER BY created_at DESC,id DESC LIMIT 1",
                (component_id,),
            ).fetchone()
            approved_by = None
            decided_at = None
            if decision == "accepted":
                if not latest_version or latest_version["created_by"] == g.dcr_principal["id"]:
                    _append_audit(conn, "update", g.dcr_principal["id"], role, "adr_decision",
                                  decision="deny", reason="independent_approval_required", component_id=component_id)
                    return jsonify(error="يلزم اعتماد مستقل عن منشئ الإصدار.", code="separation_of_duties"), 403
                approved_by, decided_at = g.dcr_principal["id"], _now()
            adr_id = uuid.uuid4().hex
            conn.execute(
                """INSERT INTO component_adr_logs(
                   id,adr_code,component_id,decision_status,rationale,is_legacy_exception,approved_by,decided_at
                   ) VALUES(?,?,?,?,?,0,?,?)""",
                (adr_id, adr_code, component_id, decision, rationale, approved_by, decided_at),
            )
            conn.execute("UPDATE registry_components SET adr_id=? WHERE id=?", (adr_id, component_id))
            _append_audit(
                conn, "update", g.dcr_principal["id"], role, "adr_record",
                component_id=component_id,
                metadata={"adr_id": adr_id, "adr_code": adr_code, "decision_status": decision,
                          "approved_by": approved_by, "legacy_exception": False},
            )
            return jsonify(adr_id=adr_id, decision_status=decision,
                           approved_by=approved_by), 201
    except sqlite3.IntegrityError:
        return jsonify(error="رمز ADR مستخدم بالفعل أو يخالف قيدًا.", code="adr_conflict"), 409
    except (sqlite3.Error, RuntimeError, ValueError):
        current_app.logger.exception("DCR ADR write failed")
        return jsonify(error="تعذر تسجيل ADR والتدقيق ذريًا.", code="dcr_write_failed"), 503


@dcr.get("/adr")
def list_adr():
    try:
        with _transaction(_connect()) as conn:
            rows = conn.execute(
                """SELECT a.id,a.adr_code,a.component_id,a.decision_status,a.rationale,
                          a.is_legacy_exception,a.approved_by,a.decided_at,c.slug
                   FROM component_adr_logs a JOIN registry_components c ON c.id=a.component_id
                   ORDER BY a.decided_at DESC,a.id DESC LIMIT 500"""
            ).fetchall()
            result = [dict(row) for row in rows]
            if g.dcr_principal["role_key"] != "super_admin":
                for row in result:
                    row["slug"] = None
            return jsonify(decisions=result)
    except (sqlite3.Error, RuntimeError):
        return jsonify(error="قاعدة Registry غير متاحة.", code="dcr_schema_unavailable"), 503


@dcr.post("/versions/<version_id>/activation")
def activate_version(version_id):
    denied = _role_required("super_admin")
    if denied:
        return denied
    data = request.get_json(silent=True) or {}
    if data.get("confirm") is not True:
        return jsonify(error="يلزم تأكيد التفعيل صراحةً.", code="explicit_confirmation_required"), 422
    try:
        with _transaction(_connect()) as conn:
            version = _version(conn, version_id)
            if not version:
                return jsonify(error="الإصدار غير موجود.", code="not_found"), 404
            gate = _latest_gate(conn, version_id)
            if not gate or gate["gate_status"] != "passed":
                _append_audit(conn, "activate", g.dcr_principal["id"], "super_admin",
                              "activation_denied", decision="deny", reason="gate_not_passed",
                              component_id=version["component_id"], metadata={"version_id": version_id})
                return jsonify(error="بوابة الاختبار غير مجتازة.", code="activation_gate_failed"), 422
            gate_flags = (
                gate["unit_coverage_pct"] is not None
                and float(gate["unit_coverage_pct"]) >= 80
                and gate["static_checks_passed"] == 1
                and gate["security_scan_passed"] == 1
                and gate["staging_test_passed"] == 1
                and gate["roadmap_triple_check"] == 1
            )
            actual = _sha256(version["config_payload"])
            evidence = _gate_evidence(conn, version["component_id"], gate["id"])
            adr = conn.execute(
                "SELECT * FROM component_adr_logs WHERE id=? AND component_id=?",
                (version["adr_id"], version["component_id"]),
            ).fetchone() if version["adr_id"] else None
            if (not gate_flags or actual != version["checksum_sha256"]
                    or not evidence or evidence.get("checksum_sha256") != actual
                    or not adr or adr["decision_status"] != "accepted"
                    or not adr["approved_by"] or adr["approved_by"] == version["created_by"]
                    or adr["approved_by"] == g.dcr_principal["id"]):
                _append_audit(conn, "activate", g.dcr_principal["id"], "super_admin",
                              "activation_denied", decision="deny", reason="activation_preconditions_incomplete",
                              component_id=version["component_id"],
                              metadata={"version_id": version_id, "checksum_verified": actual == version["checksum_sha256"],
                                        "gate_id": gate["id"]})
                return jsonify(error="شروط الاختبار أو البصمة أو الاعتماد المستقل غير مكتملة.", code="activation_preconditions_failed"), 422
            conn.execute(
                """UPDATE registry_components SET active_version_id=?,status='active'
                   WHERE id=?""",
                (version_id, version["component_id"]),
            )
            _append_audit(
                conn, "activate", g.dcr_principal["id"], "super_admin", "component_activation",
                component_id=version["component_id"],
                metadata={"version_id": version_id, "gate_id": gate["id"],
                          "checksum_sha256": actual, "runtime_execution_enabled": False},
            )
            return jsonify(component_id=version["component_id"], version_id=version_id,
                           status="active", operational=False, runtime_execution_enabled=False), 200
    except (sqlite3.Error, RuntimeError, ValueError):
        current_app.logger.exception("DCR activation failed")
        return jsonify(error="تعذر إتمام التفعيل والتدقيق ذريًا.", code="dcr_write_failed"), 503


@dcr.post("/components/<component_id>/block")
def block_component(component_id):
    denied = _role_required("super_admin")
    if denied:
        return denied
    data = request.get_json(silent=True) or {}
    reason = str(data.get("reason") or "platform_admin_block").strip()[:500]
    try:
        with _transaction(_connect()) as conn:
            component = _component(conn, component_id)
            if not component:
                return jsonify(error="المكون غير موجود.", code="not_found"), 404
            conn.execute(
                "UPDATE registry_components SET status='blocked',legacy_path_blocked=1 WHERE id=?",
                (component_id,),
            )
            _append_audit(conn, "block", g.dcr_principal["id"], "super_admin",
                          "component_block", component_id=component_id,
                          metadata={"reason": reason, "legacy_path_blocked": True})
            return jsonify(component_id=component_id, status="blocked",
                           legacy_path_blocked=True, operational=False), 200
    except (sqlite3.Error, RuntimeError, ValueError):
        current_app.logger.exception("DCR block failed")
        return jsonify(error="تعذر تسجيل الحظر بأمان.", code="dcr_write_failed"), 503


@dcr.get("/audit")
def audit_log():
    try:
        with _transaction(_connect()) as conn:
            rows = conn.execute(
                """SELECT id,component_id,action,actor_id,actor_role,channel,metadata_json,created_at
                   FROM component_audit_logs ORDER BY created_at DESC,id DESC LIMIT 500"""
            ).fetchall()
            return jsonify(events=[dict(row) for row in rows], append_only=True)
    except (sqlite3.Error, RuntimeError):
        return jsonify(error="سجل التدقيق غير متاح.", code="dcr_audit_unavailable"), 503


def register_dcr(app) -> None:
    """Register routes only; no DDL, DB creation, migration, or legacy route access."""
    app.config.setdefault("MINTORA_DCR_DB_PATH", os.environ.get("MINTORA_DCR_DB_PATH") or None)
    app.config.setdefault("MINTORA_RBAC_DB_PATH", os.environ.get("MINTORA_RBAC_DB_PATH") or None)
    app.config.setdefault("PLATFORM_ADMIN_DB_PATH", os.environ.get("MINTORA_PLATFORM_ADMIN_DB_PATH") or None)
    app.config.setdefault("MINTORA_TENANT_REGISTRY_PATH", os.environ.get("MINTORA_TENANT_REGISTRY_PATH") or None)
    register_admin_sessions(app)
    if "dynamic_component_registry" not in app.blueprints:
        app.register_blueprint(dcr)
