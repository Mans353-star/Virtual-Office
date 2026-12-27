"""DCR and admin-session acceptance tests; synthetic disposable SQLite only."""
import hashlib
import json
import sqlite3

import pytest
from flask import Flask

import admin_session as admin_session_module
import dynamic_component_registry as dcr_module
from admin_session import register_admin_sessions
from dcr_schema import (
    EXPECTED_TABLES,
    initialize_dcr_staging_database,
    initialize_dcr_test_database,
    validate_dcr_schema,
)
from dynamic_component_registry import (
    gate_attestation_signature,
    record_test_gate,
    register_dcr,
)


def _principal(user_id="synthetic-uploader", role="super_admin"):
    return {
        "id": user_id,
        "role_key": role,
        "token_version": 0,
        "organization_id": None,
        "location_id": None,
        "department_id": None,
    }


def _manifest(slug="synthetic-office", component_type="office", version="1.0.0", dependencies=None):
    return {
        "manifest_version": "1.0",
        "component": {
            "slug": slug,
            "type": component_type,
            "ui_display_name": "Synthetic Office",
            "description": "Synthetic-only acceptance fixture",
        },
        "version": {"number": version},
        "dependencies": dependencies or [],
        "capabilities": ["display"],
        "permissions": ["registry.read"],
        "configuration": {"display": {"enabled": True}},
        "acceptance": {"required_suites": ["schema", "security", "scope", "audit"]},
    }


def _app(monkeypatch, tmp_path, role="super_admin"):
    monkeypatch.setenv("MINTORA_ENV", "test")
    db_path = tmp_path / "synthetic-dcr.sqlite3"
    initialize_dcr_test_database(str(db_path))
    app = Flask("dcr-test")
    app.config.update(
        SECRET_KEY="synthetic-flask-session-secret",
        MINTORA_ADMIN_SESSION_SECRET="synthetic-admin-session-secret-at-least-32-bytes",
        MINTORA_DCR_DB_PATH=str(db_path),
        MINTORA_RBAC_DB_PATH=str(tmp_path / "synthetic-rbac.sqlite3"),
        PLATFORM_ADMIN_DB_PATH=str(tmp_path / "synthetic-platform-admin.sqlite3"),
    )
    register_dcr(app)
    principal = _principal(role=role)
    monkeypatch.setattr(dcr_module, "current_admin_principal", lambda: (principal, None))
    return app, db_path, principal


def _create_component(client, slug="synthetic-office", component_type="office"):
    response = client.post(
        "/api/v2/admin/dcr/components",
        json={
            "slug": slug,
            "component_type": component_type,
            "ui_display_name": "Synthetic Office",
        },
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["component_id"]


def test_authoritative_schema_has_exactly_six_approved_tables_and_indexes(tmp_path, monkeypatch):
    monkeypatch.setenv("MINTORA_ENV", "test")
    path = tmp_path / "schema.sqlite3"
    result = initialize_dcr_test_database(str(path))
    assert set(result["tables"]) == EXPECTED_TABLES
    assert result["integrity_check"] == "ok"
    conn = sqlite3.connect(path)
    assert validate_dcr_schema(conn)["foreign_key_violations"] == 0
    columns = {
        table: {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for table in EXPECTED_TABLES
    }
    assert {"id", "slug", "component_type", "status", "registration_channel",
            "legacy_path_blocked", "ui_display_name", "ui_masked", "adr_id",
            "active_version_id"} == columns["registry_components"]
    assert {"id", "component_id", "version", "schema_format", "config_payload",
            "checksum_sha256", "is_rollback_target", "created_by", "created_at"} == columns["component_versions"]
    assert {"id", "parent_id", "dependency_id", "min_version", "is_required"} == columns["component_dependencies"]
    assert {"id", "version_id", "unit_coverage_pct", "static_checks_passed",
            "security_scan_passed", "staging_test_passed", "roadmap_triple_check",
            "gate_status", "evaluated_at"} == columns["component_test_gates"]
    assert {"id", "adr_code", "component_id", "decision_status", "rationale",
            "is_legacy_exception", "approved_by", "decided_at"} == columns["component_adr_logs"]
    assert {"id", "component_id", "action", "actor_id", "actor_role",
            "channel", "metadata_json", "created_at"} == columns["component_audit_logs"]
    not_null = {
        table: {row[1] for row in conn.execute(f"PRAGMA table_info({table})") if row[3]}
        for table in EXPECTED_TABLES
    }
    assert not_null["registry_components"] == {"slug"}
    assert not_null["component_versions"] == {"version", "config_payload", "checksum_sha256", "created_by"}
    assert not_null["component_dependencies"] == set()
    assert not_null["component_test_gates"] == set()
    assert not_null["component_adr_logs"] == {"adr_code", "rationale"}
    assert not_null["component_audit_logs"] == {"actor_id", "actor_role", "channel", "created_at"}
    conn.close()


def test_audit_table_is_append_only(tmp_path, monkeypatch):
    monkeypatch.setenv("MINTORA_ENV", "test")
    path = tmp_path / "audit.sqlite3"
    initialize_dcr_test_database(str(path))
    conn = sqlite3.connect(path)
    conn.execute(
        """INSERT INTO component_audit_logs(
           id,action,actor_id,actor_role,channel,metadata_json,created_at
           ) VALUES('audit-1','create','synthetic','super_admin','test','{}','now')"""
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE component_audit_logs SET action='block' WHERE id='audit-1'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM component_audit_logs WHERE id='audit-1'")
    conn.close()


def test_test_and_staging_provisioners_are_explicit_and_never_overwrite(tmp_path, monkeypatch):
    path = tmp_path / "staging" / "registry.sqlite3"
    monkeypatch.setenv("MINTORA_ENV", "staging")
    monkeypatch.setenv("MINTORA_DCR_STAGING_INIT", "0")
    with pytest.raises(PermissionError):
        initialize_dcr_staging_database(str(path), str(tmp_path / "staging"))
    monkeypatch.setenv("MINTORA_DCR_STAGING_INIT", "1")
    result = initialize_dcr_staging_database(str(path), str(tmp_path / "staging"))
    assert set(result["tables"]) == EXPECTED_TABLES
    with pytest.raises(FileExistsError):
        initialize_dcr_staging_database(str(path), str(tmp_path / "staging"))


def test_registration_does_not_create_or_migrate_database(monkeypatch, tmp_path):
    db_path = tmp_path / "not-created.sqlite3"
    app = Flask("dcr-no-ddl")
    app.config.update(
        SECRET_KEY="synthetic-flask-session-secret",
        MINTORA_ADMIN_SESSION_SECRET="synthetic-admin-session-secret-at-least-32-bytes",
        MINTORA_DCR_DB_PATH=str(db_path),
    )
    register_dcr(app)
    assert "dynamic_component_registry" in app.blueprints
    assert "mintora_admin_sessions" in app.blueprints
    assert not db_path.exists()


def test_manifest_is_declarative_and_rejects_executable_or_secret_content():
    manifest = _manifest()
    digest = hashlib.sha256(json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                       separators=(",", ":")).encode("utf-8")).hexdigest()
    parsed, payload, actual, error = dcr_module._validate_manifest(manifest)
    assert error is None
    assert parsed == manifest
    assert len(payload.encode("utf-8")) > 0
    assert actual == digest

    unsafe = _manifest()
    unsafe["configuration"]["python_code"] = "print('no')"
    assert dcr_module._validate_manifest(unsafe)[3] == "manifest_contains_executable_or_secret_content"

    unknown = _manifest()
    unknown["arbitrary_runtime"] = True
    assert dcr_module._validate_manifest(unknown)[3] == "manifest_keys_invalid"


def test_component_version_gate_adr_and_activation_are_separate(monkeypatch, tmp_path):
    app, db_path, principal = _app(monkeypatch, tmp_path)
    client = app.test_client()

    component_id = _create_component(client)
    uploaded = client.post(
        f"/api/v2/admin/dcr/components/{component_id}/versions",
        json={"manifest": _manifest()},
    )
    assert uploaded.status_code == 201, uploaded.get_json()
    version_id = uploaded.get_json()["version_id"]
    checksum = uploaded.get_json()["checksum_sha256"]

    blocked = client.post(
        f"/api/v2/admin/dcr/versions/{version_id}/activation",
        json={"confirm": True},
    )
    assert blocked.status_code == 422

    secret = "synthetic-dcr-gate-signing-secret-32-bytes"
    monkeypatch.setenv("MINTORA_DCR_GATE_SIGNING_SECRET", secret)
    payload = {
        "version_id": version_id,
        "unit_coverage_pct": 91.5,
        "static_checks_passed": True,
        "security_scan_passed": True,
        "staging_test_passed": True,
        "roadmap_triple_check": True,
        "checksum_sha256": checksum,
        "evaluated_at": "2026-12-27T10:00:00+00:00",
        "evaluator_id": "synthetic-ci-runner",
    }
    signature = gate_attestation_signature(payload, secret=secret)
    gate = record_test_gate(str(db_path), payload, signature)
    assert gate["gate_status"] == "passed"

    # The uploader cannot approve their own version.
    same_actor = client.post(
        f"/api/v2/admin/dcr/components/{component_id}/adr",
        json={"adr_code": "ADR-SYN-001", "rationale": "Synthetic decision", "decision_status": "accepted"},
    )
    assert same_actor.status_code == 403

    principal["id"] = "synthetic-independent-approver"
    accepted = client.post(
        f"/api/v2/admin/dcr/components/{component_id}/adr",
        json={"adr_code": "ADR-SYN-001", "rationale": "Synthetic independent approval", "decision_status": "accepted"},
    )
    assert accepted.status_code == 201, accepted.get_json()

    # Activation requires a different PlatformAdmin from the ADR approver.
    same_approver = client.post(
        f"/api/v2/admin/dcr/versions/{version_id}/activation",
        json={"confirm": True},
    )
    assert same_approver.status_code == 422

    principal["id"] = "synthetic-independent-activator"
    activated = client.post(
        f"/api/v2/admin/dcr/versions/{version_id}/activation",
        json={"confirm": True},
    )
    assert activated.status_code == 200, activated.get_json()
    assert activated.get_json()["operational"] is False
    assert activated.get_json()["runtime_execution_enabled"] is False

    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT status,active_version_id,legacy_path_blocked FROM registry_components WHERE id=?",
        (component_id,),
    ).fetchone()
    assert row == ("active", version_id, 1)
    assert conn.execute("SELECT COUNT(*) FROM component_audit_logs").fetchone()[0] >= 5
    conn.close()


def test_unresolved_dependencies_and_cycles_are_rejected(monkeypatch, tmp_path):
    app, _, _ = _app(monkeypatch, tmp_path)
    client = app.test_client()
    component_id = _create_component(client)
    missing = client.post(
        f"/api/v2/admin/dcr/components/{component_id}/versions",
        json={"manifest": _manifest(dependencies=[{"slug": "missing-component", "required": True}])},
    )
    assert missing.status_code == 422
    assert missing.get_json()["code"] == "dependency_unresolved"

    dependency_id = _create_component(client, "synthetic-dependency", "logic")
    parent = client.post(
        f"/api/v2/admin/dcr/components/{component_id}/versions",
        json={"manifest": _manifest(dependencies=[{"slug": "synthetic-dependency", "required": True}])},
    )
    assert parent.status_code == 201
    # A dependency cannot point back to the parent once the first edge exists.
    cycle = client.post(
        f"/api/v2/admin/dcr/components/{dependency_id}/versions",
        json={"manifest": _manifest("synthetic-dependency", "logic",
                                   dependencies=[{"slug": "synthetic-office", "required": True}])},
    )
    assert cycle.status_code == 422
    assert cycle.get_json()["code"] == "dependency_cycle"


def test_security_reviewer_can_review_but_cannot_manage_or_activate(monkeypatch, tmp_path):
    app, _, _ = _app(monkeypatch, tmp_path, role="security_reviewer")
    client = app.test_client()
    denied = client.post(
        "/api/v2/admin/dcr/components",
        json={"slug": "reviewer-component", "component_type": "tool", "ui_display_name": "No"},
    )
    assert denied.status_code == 403
    assert client.get("/api/v2/admin/dcr/overview").status_code == 200
    events = client.get("/api/v2/admin/dcr/audit").get_json()["events"]
    assert any(json.loads(event["metadata_json"]).get("decision") == "deny" for event in events)


def test_auditor_is_read_only_and_body_roles_are_never_trusted(monkeypatch, tmp_path):
    app, _, _ = _app(monkeypatch, tmp_path, role="auditor")
    client = app.test_client()
    assert client.get("/api/v2/admin/dcr/components").status_code == 200
    denied = client.post(
        "/api/v2/admin/dcr/components",
        json={"slug": "forged", "component_type": "tool", "ui_display_name": "Forged",
              "actor_id": "forged-user", "actor_role": "super_admin", "role": "super_admin"},
    )
    assert denied.status_code == 403


def test_missing_registry_fails_closed_without_creating_file(monkeypatch, tmp_path):
    app = Flask("dcr-missing")
    app.config.update(
        SECRET_KEY="synthetic-flask-session-secret",
        MINTORA_ADMIN_SESSION_SECRET="synthetic-admin-session-secret-at-least-32-bytes",
        MINTORA_DCR_DB_PATH=str(tmp_path / "missing.sqlite3"),
    )
    register_dcr(app)
    monkeypatch.setattr(dcr_module, "current_admin_principal", lambda: (_principal(), None))
    response = app.test_client().get("/api/v2/admin/dcr/overview")
    assert response.status_code == 503
    assert not (tmp_path / "missing.sqlite3").exists()


def test_admin_cookie_is_independent_of_rbac_cookie_and_requires_csrf(monkeypatch):
    app = Flask("admin-session-isolation-test")
    app.config.update(
        SECRET_KEY="synthetic-flask-secret",
        MINTORA_ADMIN_SESSION_SECRET="synthetic-admin-cookie-secret-at-least-32-bytes",
    )
    register_admin_sessions(app)
    principal = _principal("synthetic-admin", "security_reviewer")
    monkeypatch.setattr(
        admin_session_module, "resolve_admin_principal",
        lambda user_id, token_version: principal if user_id == principal["id"] and token_version == 0 else None,
    )
    monkeypatch.setattr(admin_session_module, "_record_session_audit", lambda *args, **kwargs: None)

    issuer = app.test_client()
    with issuer.session_transaction() as rbac_session:
        rbac_session["mintora_rbac_authenticated"] = True
        rbac_session["mintora_rbac_user_id"] = principal["id"]
        rbac_session["mintora_rbac_token_version"] = 0

    issued = issuer.post("/api/v2/admin/session", json={"role": "super_admin"})
    assert issued.status_code == 200, issued.get_json()
    assert issued.get_json()["role"] == "security_reviewer"
    token = issuer.get_cookie("mintora_admin_session", path="/api/v2/admin").value

    # The admin cookie works in a fresh client without any Flask/RBAC user-session cookie.
    isolated_client = app.test_client()
    isolated_client.set_cookie("mintora_admin_session", token, path="/api/v2/admin")
    inspected = isolated_client.get("/api/v2/admin/session")
    assert inspected.status_code == 200
    assert inspected.get_json()["role"] == "security_reviewer"

    no_csrf = isolated_client.delete("/api/v2/admin/session")
    assert no_csrf.status_code == 403
    csrf = issued.get_json()["csrf_token"]
    ended = isolated_client.delete("/api/v2/admin/session", headers={"X-Admin-CSRF": csrf})
    assert ended.status_code == 200
    assert ended.get_json()["admin_session"] is False
