"""RBAC-owned child resources for scoped offices.

Legacy tenant-local office tables and routes are intentionally untouched.
All child ownership is derived from the persisted office_scope parent row.
"""
from __future__ import annotations

import json
import sqlite3
import uuid

from flask import Blueprint, jsonify, request

import mintora_auth_v2 as auth
import mintora_rbac as rbac

office_resources = Blueprint("mintora_scoped_office_resources", __name__)
RESOURCE_TYPES = {"logic_binding", "factory_draft", "agent_role", "reference_usage"}
AGENT_ROLES = {"manager", "analyst", "executor", "monitor", "research", "reporter", "communicator"}
DRAFT_STATES = {"draft", "submitted", "approved", "rejected"}


def _init_tables(path: str) -> None:
    with rbac.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS office_owned_resources (
                resource_id TEXT PRIMARY KEY,
                office_id TEXT NOT NULL REFERENCES office_scope(office_id) ON DELETE RESTRICT,
                resource_type TEXT NOT NULL CHECK(resource_type IN
                    ('logic_binding','factory_draft','agent_role','reference_usage')),
                resource_key TEXT NOT NULL CHECK(length(trim(resource_key)) BETWEEN 1 AND 120),
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK(status IN ('active','inactive','draft','submitted','approved','rejected')),
                payload_json TEXT NOT NULL CHECK(length(payload_json) <= 262144),
                created_by TEXT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
                updated_by TEXT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(office_id, resource_type, resource_key),
                UNIQUE(resource_id, office_id, resource_type)
            );
            CREATE INDEX IF NOT EXISTS idx_office_owned_resources_parent
                ON office_owned_resources(office_id, resource_type, status, created_at DESC);
            CREATE TABLE IF NOT EXISTS office_owned_resource_history (
                history_id TEXT PRIMARY KEY,
                resource_id TEXT NOT NULL,
                office_id TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                version INTEGER NOT NULL CHECK(version > 0),
                action TEXT NOT NULL CHECK(action IN ('created','updated','submitted','approved','rejected','deleted')),
                payload_json TEXT NOT NULL CHECK(length(payload_json) <= 262144),
                actor_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
                created_at TEXT NOT NULL,
                UNIQUE(resource_id, version),
                FOREIGN KEY(resource_id, office_id, resource_type)
                    REFERENCES office_owned_resources(resource_id, office_id, resource_type)
                    ON DELETE RESTRICT
            );
            CREATE INDEX IF NOT EXISTS idx_office_owned_history_parent
                ON office_owned_resource_history(office_id, resource_type, created_at DESC);
            CREATE TRIGGER IF NOT EXISTS office_owned_history_no_update
                BEFORE UPDATE ON office_owned_resource_history
                BEGIN SELECT RAISE(ABORT, 'office resource history is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS office_owned_history_no_delete
                BEFORE DELETE ON office_owned_resource_history
                BEGIN SELECT RAISE(ABORT, 'office resource history is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS office_owned_resource_owner_immutable
                BEFORE UPDATE OF resource_id, office_id, resource_type, resource_key, created_by
                ON office_owned_resources
                BEGIN SELECT RAISE(ABORT, 'office resource ownership is immutable'); END;
            """
        )


def _audit(conn, principal, action, outcome, office_id, resource_id=None, details=None):
    auth._office_audit(
        conn, principal, action, outcome, office_id=office_id,
        details={"resource_id": resource_id, **(details or {})},
    )


def _parent(conn, office_id):
    return conn.execute(
        "SELECT * FROM office_scope WHERE office_id=?", (office_id,)
    ).fetchone()


def _allowed(principal, parent):
    return bool(parent) and auth._office_scope_allowed(principal, dict(parent))


def _worker(principal):
    return principal.get("role_key") == "client_worker"


def _clean_payload(data):
    if not isinstance(data, dict):
        raise ValueError("payload must be an object")
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(raw.encode("utf-8")) > 262144:
        raise ValueError("payload exceeds 256 KiB")
    return raw


def _validate_key(resource_type, key):
    key = str(key or "").strip()
    if not 1 <= len(key) <= 120 or any(ord(c) < 32 for c in key):
        raise ValueError("invalid resource_key")
    if resource_type == "agent_role" and key not in AGENT_ROLES:
        raise ValueError("unsupported agent role")
    return key


def _history(conn, row, principal, action, payload):
    version = conn.execute(
        "SELECT COALESCE(MAX(version),0)+1 FROM office_owned_resource_history WHERE resource_id=?",
        (row["resource_id"],),
    ).fetchone()[0]
    conn.execute(
        """INSERT INTO office_owned_resource_history
           (history_id,resource_id,office_id,resource_type,version,action,
            payload_json,actor_user_id,created_at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (uuid.uuid4().hex, row["resource_id"], row["office_id"], row["resource_type"],
         version, action, payload, principal["id"], auth._stamp()),
    )


def _public(row):
    return {
        "resource_id": row["resource_id"], "office_id": row["office_id"],
        "resource_type": row["resource_type"], "resource_key": row["resource_key"],
        "status": row["status"], "payload": json.loads(row["payload_json"]),
        "created_by": row["created_by"], "updated_by": row["updated_by"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


@office_resources.route(
    "/api/v2/scoped/offices/<office_id>/resources/<resource_type>",
    methods=["GET", "POST"],
)
def collection(office_id, resource_type):
    principal = auth._request_scoped_principal()
    if not principal:
        return jsonify(error="النطاق غير صالح.", code="scope_invalid"), 401
    if resource_type not in RESOURCE_TYPES:
        return jsonify(error="نوع المورد غير مدعوم.", code="unsupported_resource"), 404
    with rbac.connect(auth._db_path()) as conn:
        parent = _parent(conn, office_id)
        if not parent:
            return jsonify(error="المكتب غير موجود.", code="not_found"), 404
        if parent["status"] == "disabled":
            _audit(conn, principal, "office_resource_access_denied", "denied", office_id,
                   details={"reason": "office_disabled", "resource_type": resource_type})
            return jsonify(error="المكتب معطّل.", code="office_disabled"), 409
        if not _allowed(principal, parent):
            _audit(conn, principal, "office_resource_list_denied" if request.method == "GET"
                   else "office_resource_create_denied", "denied", office_id,
                   details={"resource_type": resource_type})
            return jsonify(error="محاولة الوصول خارج النطاق المصرح به.", code="scope_forbidden"), 403
        if request.method == "GET":
            rows = conn.execute(
                """SELECT * FROM office_owned_resources WHERE office_id=? AND resource_type=?
                   AND status NOT IN ('inactive','rejected') ORDER BY created_at DESC LIMIT 1000""",
                (office_id, resource_type),
            ).fetchall()
            _audit(conn, principal, "office_resource_list", "success", office_id,
                   details={"resource_type": resource_type, "returned_count": len(rows)})
            return jsonify(resources=[_public(row) for row in rows])
        if _worker(principal):
            _audit(conn, principal, "office_resource_create_denied", "denied", office_id,
                   details={"resource_type": resource_type, "reason": "read_only_role"})
            return jsonify(error="دور Client/Worker للقراءة فقط.", code="read_only_role"), 403
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify(error="بيانات المورد يجب أن تكون كائناً.", code="invalid_resource"), 400
        try:
            key = _validate_key(resource_type, data.get("resource_key"))
            payload = _clean_payload(data.get("payload"))
        except ValueError as exc:
            return jsonify(error="بيانات المورد غير صالحة.", code="invalid_resource",
                           detail=str(exc)), 400
        status = "draft" if resource_type == "factory_draft" else "active"
        if resource_type == "factory_draft" and data.get("status", "draft") != "draft":
            return jsonify(error="يجب إنشاء المسودة بحالة draft أولاً.", code="invalid_transition"), 400
        if resource_type == "agent_role" and data.get("status", "active") != "active":
            return jsonify(error="حالة الدور غير صالحة عند الإنشاء.", code="invalid_status"), 400
        resource_id, stamp = uuid.uuid4().hex, auth._stamp()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """INSERT INTO office_owned_resources
                   (resource_id,office_id,resource_type,resource_key,status,payload_json,
                    created_by,updated_by,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (resource_id, office_id, resource_type, key, status, payload,
                 principal["id"], principal["id"], stamp, stamp),
            )
            row = conn.execute(
                "SELECT * FROM office_owned_resources WHERE resource_id=?", (resource_id,)
            ).fetchone()
            _history(conn, row, principal, "created", payload)
            _audit(conn, principal, "office_resource_create", "success", office_id,
                   resource_id, {"resource_type": resource_type})
        except sqlite3.IntegrityError:
            return jsonify(error="المورد موجود بالفعل أو بيانات الملكية غير صالحة.",
                           code="resource_conflict"), 409
        return jsonify(ok=True, resource=_public(row)), 201


@office_resources.route(
    "/api/v2/scoped/offices/<office_id>/resources/<resource_type>/<resource_id>",
    methods=["GET", "PATCH", "DELETE"],
)
def detail(office_id, resource_type, resource_id):
    principal = auth._request_scoped_principal()
    if not principal:
        return jsonify(error="النطاق غير صالح.", code="scope_invalid"), 401
    if resource_type not in RESOURCE_TYPES:
        return jsonify(error="نوع المورد غير مدعوم.", code="unsupported_resource"), 404
    with rbac.connect(auth._db_path()) as conn:
        parent = _parent(conn, office_id)
        if not parent:
            return jsonify(error="المكتب غير موجود.", code="not_found"), 404
        if parent["status"] == "disabled":
            _audit(conn, principal, "office_resource_access_denied", "denied", office_id,
                   resource_id, {"reason": "office_disabled", "resource_type": resource_type})
            return jsonify(error="المكتب معطّل.", code="office_disabled"), 409
        row = conn.execute(
            """SELECT * FROM office_owned_resources
               WHERE resource_id=? AND office_id=? AND resource_type=?""",
            (resource_id, office_id, resource_type),
        ).fetchone()
        if not row:
            return jsonify(error="المورد غير موجود.", code="not_found"), 404
        if not _allowed(principal, parent):
            _audit(conn, principal, "office_resource_read_denied" if request.method == "GET"
                   else "office_resource_mutation_denied", "denied", office_id,
                   resource_id, {"resource_type": resource_type})
            return jsonify(error="محاولة الوصول خارج النطاق المصرح به.", code="scope_forbidden"), 403
        if request.method == "GET":
            _audit(conn, principal, "office_resource_read", "success", office_id, resource_id)
            return jsonify(resource=_public(row))
        if _worker(principal):
            _audit(conn, principal, "office_resource_mutation_denied", "denied", office_id,
                   resource_id, {"reason": "read_only_role"})
            return jsonify(error="دور Client/Worker للقراءة فقط.", code="read_only_role"), 403
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT * FROM office_owned_resources
               WHERE resource_id=? AND office_id=? AND resource_type=?""",
            (resource_id, office_id, resource_type),
        ).fetchone()
        if request.method == "DELETE":
            if resource_type == "factory_draft" and row["status"] in {"submitted", "approved", "rejected"}:
                _audit(conn, principal, "office_draft_delete_denied", "denied", office_id,
                       resource_id, {"reason": "draft_locked", "status": row["status"]})
                return jsonify(error="المسودة المرسلة أو المحسومة لا يمكن حذفها.", code="draft_locked"), 409
            conn.execute(
                "UPDATE office_owned_resources SET status='inactive',updated_by=?,updated_at=? WHERE resource_id=?",
                (principal["id"], auth._stamp(), resource_id),
            )
            _history(conn, row, principal, "deleted", row["payload_json"])
            _audit(conn, principal, "office_resource_delete", "success", office_id, resource_id)
            return jsonify(ok=True, deleted=True, resource_id=resource_id)
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify(error="بيانات المورد يجب أن تكون كائناً.", code="invalid_resource"), 400
        if resource_type == "factory_draft":
            if row["status"] in {"approved", "rejected"}:
                return jsonify(error="المسودة بعد قرار الاعتماد غير قابلة للتعديل.", code="draft_finalized"), 409
            if row["status"] == "submitted" and "payload" in data:
                return jsonify(error="لا يمكن تعديل محتوى المسودة بعد إرسالها للمراجعة.", code="draft_locked"), 409
        if set(data) - {"payload", "status"}:
            _audit(conn, principal, "office_resource_immutable_fields_denied", "denied",
                   office_id, resource_id, {"fields": sorted(set(data) - {"payload", "status"})})
            return jsonify(error="حقول المورد غير المسموح بها.", code="immutable_resource_fields"), 403
        payload = row["payload_json"]
        if "payload" in data:
            try:
                payload = _clean_payload(data["payload"])
            except ValueError:
                return jsonify(error="محتوى المورد غير صالح.", code="invalid_payload"), 400
        status = row["status"]
        if "status" in data:
            requested = str(data["status"])
            if resource_type == "factory_draft":
                if requested not in DRAFT_STATES:
                    return jsonify(error="حالة المسودة غير صالحة.", code="invalid_status"), 400
                if requested in {"approved", "rejected"}:
                    if principal["role_key"] not in {"super_admin", "organization_admin"}:
                        _audit(conn, principal, "office_draft_approval_denied", "denied",
                               office_id, resource_id, {"requested_status": requested})
                        return jsonify(error="اعتماد المسودة محصور في الإدارة العليا المخولة.",
                                       code="approval_forbidden"), 403
                    if row["status"] != "submitted":
                        return jsonify(error="لا يمكن اعتماد مسودة لم تُرسل للمراجعة.",
                                       code="invalid_transition"), 409
                    action = requested
                elif requested == "submitted":
                    if row["status"] != "draft":
                        return jsonify(error="انتقال حالة المسودة غير صالح.",
                                       code="invalid_transition"), 409
                    action = "submitted"
                else:
                    if row["status"] != "draft":
                        return jsonify(error="لا يمكن إعادة مسودة إلى draft بعد إرسالها.",
                                       code="invalid_transition"), 409
                    action = "updated"
                status = requested
            elif requested not in {"active", "inactive"}:
                return jsonify(error="حالة المورد غير صالحة.", code="invalid_status"), 400
            else:
                status = requested
                action = "updated"
        else:
            action = "updated"
        stamp = auth._stamp()
        conn.execute(
            """UPDATE office_owned_resources
               SET payload_json=?,status=?,updated_by=?,updated_at=? WHERE resource_id=?""",
            (payload, status, principal["id"], stamp, resource_id),
        )
        updated = conn.execute(
            "SELECT * FROM office_owned_resources WHERE resource_id=?", (resource_id,)
        ).fetchone()
        _history(conn, updated, principal, action, payload)
        audit_action = "office_draft_" + action if resource_type == "factory_draft" else "office_resource_update"
        _audit(conn, principal, audit_action, "success", office_id, resource_id,
               {"resource_type": resource_type, "status": status})
        return jsonify(ok=True, resource=_public(updated))


@office_resources.get("/api/v2/scoped/offices/<office_id>/resources/<resource_type>/<resource_id>/history")
def history(office_id, resource_type, resource_id):
    principal = auth._request_scoped_principal()
    if not principal:
        return jsonify(error="النطاق غير صالح.", code="scope_invalid"), 401
    if resource_type not in RESOURCE_TYPES:
        return jsonify(error="نوع المورد غير مدعوم.", code="unsupported_resource"), 404
    with rbac.connect(auth._db_path()) as conn:
        parent = _parent(conn, office_id)
        if not parent:
            return jsonify(error="المكتب غير موجود.", code="not_found"), 404
        row = conn.execute(
            """SELECT 1 FROM office_owned_resources
               WHERE resource_id=? AND office_id=? AND resource_type=?""",
            (resource_id, office_id, resource_type),
        ).fetchone()
        if not row:
            return jsonify(error="المورد غير موجود.", code="not_found"), 404
        if not _allowed(principal, parent):
            _audit(conn, principal, "office_resource_history_denied", "denied", office_id,
                   resource_id, {"resource_type": resource_type})
            return jsonify(error="محاولة الوصول خارج النطاق المصرح به.", code="scope_forbidden"), 403
        rows = conn.execute(
            """SELECT history_id,resource_id,office_id,resource_type,version,action,
                      payload_json,actor_user_id,created_at
               FROM office_owned_resource_history
               WHERE resource_id=? ORDER BY version ASC""", (resource_id,),
        ).fetchall()
        _audit(conn, principal, "office_resource_history_read", "success", office_id,
               resource_id, {"versions": len(rows)})
        return jsonify(history=[{
            "history_id": r["history_id"], "resource_id": r["resource_id"],
            "office_id": r["office_id"], "resource_type": r["resource_type"],
            "version": r["version"], "action": r["action"],
            "payload": json.loads(r["payload_json"]),
            "actor_user_id": r["actor_user_id"], "created_at": r["created_at"],
        } for r in rows])


def register_office_resources(app):
    with app.app_context():
        _init_tables(auth._db_path())
    app.register_blueprint(office_resources)
