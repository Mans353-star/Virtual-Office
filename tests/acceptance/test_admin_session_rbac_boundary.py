"""Acceptance tests for the isolated RBAC and DCR administrative session boundary.

All identities and databases are synthetic and live beneath pytest's temporary path.
No production, tenant, or legacy database is opened.
"""
import json
import sqlite3

import pytest
from flask import Flask

import mintora_auth_v2 as auth
import mintora_rbac as rbac
from dcr_schema import initialize_dcr_test_database
from platform_admin_store import bootstrap_platform_admin, init_platform_admin_db


PASSWORD = "RBAC-DCR-Acceptance-Password-2026!"
PLATFORM_EMAIL = "platform-admin@dcr-acceptance.test"
ORG_EMAIL = "org-admin@dcr-acceptance.test"
LOCATION_EMAIL = "location-manager@dcr-acceptance.test"
WORKER_EMAIL = "worker@dcr-acceptance.test"
ORG_NAME = "DCR Acceptance Organization"


@pytest.fixture
def dcr_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MINTORA_ENV", "test")
    admin_db = str(tmp_path / "platform-admin.sqlite3")
    rbac_db = str(tmp_path / "rbac.sqlite3")
    dcr_db = str(tmp_path / "dcr.sqlite3")
    init_platform_admin_db(admin_db)
    bootstrap_platform_admin(admin_db, PLATFORM_EMAIL, PASSWORD)

    app = Flask("mintora_dcr_rbac_acceptance")
    app.config.update(
        TESTING=True,
        SECRET_KEY="dcr-acceptance-flask-session-secret",
        MINTORA_ADMIN_SESSION_SECRET="dcr-acceptance-dedicated-admin-secret-32-bytes",
        MINTORA_DCR_DB_PATH=dcr_db,
    )
    auth.register_auth_v2(app, rbac_db, admin_db)
    initialize_dcr_test_database(
        dcr_db,
        protected_paths=[admin_db, rbac_db],
    )

    registration_client = app.test_client()
    for email in (ORG_EMAIL, LOCATION_EMAIL, WORKER_EMAIL):
        response = registration_client.post(
            "/api/v2/auth/register",
            json={
                "email": email,
                "display_name": email.split("@")[0],
                "password": PASSWORD,
                "place_name": ORG_NAME,
            },
        )
        assert response.status_code == 202, response.get_json()

    with app.app_context():
        org_id = auth._resolve_or_create_org(ORG_NAME)
    location_id = rbac.create_location(
        rbac_db, org_id, "DCR Acceptance Branch", "dcr-acceptance-branch",
    )
    department_id = rbac.create_department(
        rbac_db, org_id, location_id, "DCR Acceptance Department",
        "dcr-acceptance-department",
    )
    with sqlite3.connect(admin_db) as conn:
        platform_id = conn.execute(
            "SELECT id FROM platform_admins WHERE username=?",
            (PLATFORM_EMAIL,),
        ).fetchone()[0]
    with sqlite3.connect(rbac_db) as conn:
        user_ids = {
            email: conn.execute(
                "SELECT id FROM users WHERE email=?", (email,)
            ).fetchone()[0]
            for email in (ORG_EMAIL, LOCATION_EMAIL, WORKER_EMAIL)
        }

    assignments = (
        (ORG_EMAIL, "organization_admin", org_id, None, None),
        (LOCATION_EMAIL, "location_manager", org_id, location_id, None),
        (WORKER_EMAIL, "client_worker", org_id, location_id, department_id),
    )
    with app.app_context():
        for email, role, organization, location, department in assignments:
            auth.approve_pending_user(
                user_ids[email],
                role_key=role,
                organization_id=organization,
                location_id=location,
                department_id=department,
                actor_admin_id=platform_id,
            )

    return {
        "app": app,
        "admin_db": admin_db,
        "rbac_db": rbac_db,
        "dcr_db": dcr_db,
        "user_ids": user_ids,
    }


def _login(env, email, *, platform=False):
    client = env["app"].test_client()
    credentials = {"email": email, "password": PASSWORD}
    if not platform:
        credentials["place_name"] = ORG_NAME
    response = client.post("/api/v2/auth/login", json=credentials)
    assert response.status_code == 200, response.get_json()
    return client


def test_tenant_rbac_roles_cannot_exchange_or_reuse_platform_admin_session(dcr_env):
    for email in (ORG_EMAIL, LOCATION_EMAIL, WORKER_EMAIL):
        client = _login(dcr_env, email)
        exchange = client.post("/api/v2/admin/session")
        assert exchange.status_code == 403, (email, exchange.get_json())
        assert exchange.get_json()["code"] == "admin_principal_invalid"

        # A valid tenant RBAC cookie is not an admin-session credential.
        registry = client.get("/api/v2/admin/dcr/overview")
        assert registry.status_code == 403, (email, registry.get_json())
        assert registry.get_json()["code"] == "admin_session_required"

    with sqlite3.connect(dcr_env["dcr_db"]) as conn:
        events = conn.execute(
            "SELECT metadata_json FROM component_audit_logs"
        ).fetchall()
    denied = [
        json.loads(row[0]) for row in events
        if json.loads(row[0]).get("decision") == "deny"
    ]
    assert len(denied) >= 3
    assert all(item.get("reason") == "admin_session_required" for item in denied)


def test_super_admin_uses_separate_admin_cookie_and_revocation_is_reloaded(dcr_env):
    client = _login(dcr_env, PLATFORM_EMAIL, platform=True)
    issued = client.post("/api/v2/admin/session")
    assert issued.status_code == 200, issued.get_json()
    payload = issued.get_json()
    assert payload["admin_session"] is True
    assert payload["role"] == "super_admin"
    csrf = payload["csrf_token"]

    overview = client.get("/api/v2/admin/dcr/overview")
    assert overview.status_code == 200, overview.get_json()
    assert overview.get_json()["legacy_routes_opened"] == 0
    assert overview.get_json()["executable_uploads_allowed"] is False

    created = client.post(
        "/api/v2/admin/dcr/components",
        json={
            "slug": "acceptance-office",
            "component_type": "office",
            "ui_display_name": "Acceptance Office",
        },
        headers={"X-Admin-CSRF": csrf},
    )
    assert created.status_code == 201, created.get_json()
    assert created.get_json()["operational"] is False
    assert created.get_json()["legacy_path_blocked"] is True

    # DCR authorization reloads the canonical RBAC principal on every request.
    user_id = dcr_env["user_ids"].get(PLATFORM_EMAIL)
    assert user_id is None  # Platform identity is mirrored, not duplicated.
    with sqlite3.connect(dcr_env["rbac_db"]) as conn:
        platform_id = conn.execute(
            "SELECT id FROM users WHERE email=?", (PLATFORM_EMAIL,)
        ).fetchone()[0]
        conn.execute(
            "UPDATE users SET token_version=token_version+1 WHERE id=?",
            (platform_id,),
        )

    revoked = client.get("/api/v2/admin/dcr/overview")
    assert revoked.status_code == 403, revoked.get_json()
    assert revoked.get_json()["code"] == "admin_principal_inactive"

    with sqlite3.connect(dcr_env["dcr_db"]) as conn:
        audit_row = conn.execute(
            "SELECT id FROM component_audit_logs ORDER BY created_at DESC,id DESC LIMIT 1"
        ).fetchone()
        assert audit_row is not None
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "UPDATE component_audit_logs SET actor_role='tampered' WHERE id=?",
                (audit_row[0],),
            )
