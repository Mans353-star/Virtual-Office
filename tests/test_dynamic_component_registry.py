"""DCR schema, isolation and lifecycle tests using disposable synthetic SQLite data only."""
import hashlib
import sqlite3

import pytest
from flask import Flask

import dynamic_component_registry as dcr_module
from dcr_schema import DCR_SCHEMA_SQL
import admin_session as admin_session_module
from admin_session import register_admin_sessions
from dynamic_component_registry import (
    _validate_manifest, record_acceptance_gate, register_dcr,
)


def _manifest():
    return {
        "manifest_version": "1.0",
        "component": {
            "key": "synthetic-office",
            "type": "office_definition",
            "display_name": "Synthetic Office",
            "description": "Synthetic acceptance fixture",
        },
        "version": {"number": "1.0.0", "compatibility": {"runtime": "1.x"}},
        "scope": {"requested_type": "platform"},
        "dependencies": [],
        "capabilities": [],
        "permissions": [],
        "configuration": {"display": {"enabled": True}},
        "acceptance": {"required_suites": ["schema", "security", "scope", "audit"]},
    }


def _app(monkeypatch, tmp_path):
    db_path = tmp_path / "synthetic-dcr.sqlite3"
    monkeypatch.setenv("MINTORA_DCR_DB_PATH", str(db_path))
    app = Flask("dcr-test")
    app.config.update(SECRET_KEY="synthetic-test-secret-not-for-production")
    register_dcr(app)
    return app, db_path


def _principal(user_id="synthetic-uploader"):
    return {
        "id": user_id, "role_key": "super_admin", "token_version": 0,
        "organization_id": None, "location_id": None, "department_id": None,
    }


def test_schema_contract_has_exactly_six_tables_and_append_only_audit():
    conn = sqlite3.connect(":memory:")
    conn.executescript(DCR_SCHEMA_SQL)
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'dcr_%'"
        )
    }
    assert tables == {
        "dcr_components", "dcr_component_versions", "dcr_artifacts",
        "dcr_gate_runs", "dcr_lifecycle_events", "dcr_audit_events",
    }
    conn.execute(
        """INSERT INTO dcr_audit_events(
           audit_id,event_timestamp,correlation_id,action,decision,reason_code,event_hash
           ) VALUES('a','now','c','x','allow','test','h')"""
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE dcr_audit_events SET action='tampered' WHERE audit_id='a'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM dcr_audit_events WHERE audit_id='a'")
    conn.close()


def test_registration_does_not_create_or_migrate_registry_database(monkeypatch, tmp_path):
    app, db_path = _app(monkeypatch, tmp_path)
    assert not db_path.exists()
    assert "dynamic_component_registry" in app.blueprints
    assert "mintora_admin_sessions" in app.blueprints
    assert not db_path.exists()


def test_manifest_is_declarative_and_rejects_executable_or_unknown_fields():
    digest, error = _validate_manifest(_manifest())
    assert error is None
    assert len(digest) == 64

    unsafe = _manifest()
    unsafe["configuration"]["python_code"] = "print('no')"
    assert _validate_manifest(unsafe)[1] == "forbidden_executable_or_secret_field"

    unknown = _manifest()
    unknown["arbitrary_runtime"] = True
    assert _validate_manifest(unknown)[1] == "unknown_or_invalid_manifest_fields"


def test_registry_lifecycle_requires_acceptance_and_independent_approval(monkeypatch, tmp_path):
    app, db_path = _app(monkeypatch, tmp_path)
    conn = sqlite3.connect(db_path)
    conn.executescript(DCR_SCHEMA_SQL)
    conn.commit()
    conn.close()

    principal = _principal()
    monkeypatch.setattr(dcr_module, "current_admin_principal", lambda: (principal, None))
    client = app.test_client()

    created = client.post("/api/v2/admin/dcr/components", json={"manifest": _manifest()})
    assert created.status_code == 201, created.get_json()
    component_id = created.get_json()["component_id"]

    uploaded = client.post(
        f"/api/v2/admin/dcr/components/{component_id}/versions",
        json={"manifest": _manifest()},
    )
    assert uploaded.status_code == 201, uploaded.get_json()
    version_id = uploaded.get_json()["version_id"]

    validated = client.post(f"/api/v2/admin/dcr/versions/{version_id}/validate")
    assert validated.status_code == 200, validated.get_json()
    assert validated.get_json()["acceptance_gate"] == "BLOCKED"

    blocked = client.post(
        f"/api/v2/admin/dcr/versions/{version_id}/approval",
        json={},
    )
    assert blocked.status_code == 403
    assert blocked.get_json()["code"] == "separation_of_duties"

    evidence = hashlib.sha256(b"synthetic-acceptance-report").hexdigest()
    record_acceptance_gate(
        str(db_path), version_id, "PASS", evidence,
        {"synthetic": True, "production_data": False, "tests_passed": 12},
        "synthetic-ci",
    )

    principal.update(id="synthetic-approver")
    approved = client.post(
        f"/api/v2/admin/dcr/versions/{version_id}/approval",
        json={},
    )
    assert approved.status_code == 200, approved.get_json()
    assert approved.get_json()["state"] == "approved"

    activated = client.post(
        f"/api/v2/admin/dcr/versions/{version_id}/activation",
        json={"confirm": True},
    )
    assert activated.status_code == 200, activated.get_json()
    assert activated.get_json()["operational"] is False
    assert activated.get_json()["runtime_execution_enabled"] is False

    conn = sqlite3.connect(db_path)
    audit_count = conn.execute("SELECT COUNT(*) FROM dcr_audit_events").fetchone()[0]
    assert audit_count >= 6
    audit_id = conn.execute("SELECT audit_id FROM dcr_audit_events LIMIT 1").fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE dcr_audit_events SET action='tampered' WHERE audit_id=?", (audit_id,))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM dcr_audit_events WHERE audit_id=?", (audit_id,))
    conn.close()


def test_missing_dcr_database_fails_closed_without_creating_it(monkeypatch, tmp_path):
    app, db_path = _app(monkeypatch, tmp_path)
    monkeypatch.setattr(
        dcr_module, "current_admin_principal",
        lambda: (_principal(), None),
    )
    response = app.test_client().get("/api/v2/admin/dcr/overview")
    assert response.status_code == 503
    assert response.get_json()["code"] == "dcr_schema_unavailable"
    assert not db_path.exists()



def test_admin_session_cookie_is_independent_of_flask_rbac_session(monkeypatch):
    app = Flask("admin-session-isolation-test")
    app.config.update(SECRET_KEY="synthetic-flask-secret", MINTORA_ADMIN_SESSION_SECRET="synthetic-admin-cookie-secret-32-bytes-minimum")
    register_admin_sessions(app)
    principal = _principal("synthetic-admin")
    monkeypatch.setattr(
        admin_session_module, "resolve_admin_principal",
        lambda user_id, token_version: principal if user_id == principal["id"] and token_version == 0 else None,
    )
    issuer = app.test_client()
    with issuer.session_transaction() as rb_session:
        rb_session["mintora_rbac_authenticated"] = True
        rb_session["mintora_rbac_user_id"] = principal["id"]
        rb_session["mintora_rbac_token_version"] = 0
    issued = issuer.post("/api/v2/admin/session")
    assert issued.status_code == 200, issued.get_json()
    token = issuer.get_cookie("mintora_admin_session").value

    # A fresh browser client has no Flask/RBAC session cookie at all.
    isolated_client = app.test_client()
    isolated_client.set_cookie("mintora_admin_session", token, path="/api/v2/admin")
    response = isolated_client.get("/api/v2/admin/session")
    assert response.status_code == 200
    assert response.get_json()["authenticated"] is True
    assert response.get_json()["role"] == "super_admin"



def test_registry_refuses_to_open_the_authoritative_rbac_database(monkeypatch, tmp_path):
    app, db_path = _app(monkeypatch, tmp_path)
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE protected_sentinel(value TEXT NOT NULL)")
    conn.execute("INSERT INTO protected_sentinel(value) VALUES('unchanged')")
    conn.commit()
    conn.close()
    app.config["MINTORA_RBAC_DB_PATH"] = str(db_path)
    monkeypatch.setattr(
        dcr_module, "current_admin_principal",
        lambda: (_principal(), None),
    )

    response = app.test_client().get("/api/v2/admin/dcr/overview")
    assert response.status_code == 503
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT value FROM protected_sentinel").fetchone()[0] == "unchanged"
    assert conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name LIKE 'dcr_%'"
    ).fetchone()[0] == 0
    conn.close()
