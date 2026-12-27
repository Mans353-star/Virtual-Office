"""End-to-end tests for organization-aware authentication and password recovery."""
import hashlib
import sqlite3

import pytest
from flask import Flask
from werkzeug.security import check_password_hash

import mintora_auth_v2 as auth
from platform_admin_store import (
    authenticate_platform_admin, bootstrap_platform_admin, init_platform_admin_db,
)


@pytest.fixture
def auth_app(tmp_path):
    app = Flask(__name__)
    app.config.update(
        TESTING=True,
        SECRET_KEY="test-only-secret-key-that-is-long-enough",
        MINTORA_PUBLIC_BASE_URL="https://mintora.example.test",
    )
    admin_db = str(tmp_path / "platform-admin.sqlite3")
    rbac_db = str(tmp_path / "rbac.sqlite3")
    init_platform_admin_db(admin_db)
    bootstrap_platform_admin(
        admin_db, "root@example.test", "Platform-Admin-Password-2026!",
    )
    legacy_registry = str(tmp_path / "legacy-registry.sqlite3")
    import mintora_tenants
    mintora_tenants.init_registry(legacy_registry, str(tmp_path / "legacy-tenants"))
    auth.register_auth_v2(app, rbac_db, admin_db, legacy_registry)
    app.config["TEST_RBAC_DB"] = rbac_db
    app.config["TEST_ADMIN_DB"] = admin_db
    app.config["TEST_LEGACY_REGISTRY"] = legacy_registry
    return app


def register(client, *, email="worker@example.test", place="Mintora Cairo"):
    return client.post(
        "/api/v2/auth/register",
        json={
            "email": email,
            "display_name": "Test Worker",
            "password": "Worker-Password-2026-Strong!",
            "place_name": place,
        },
    )


def _user_id(app, email="worker@example.test"):
    with sqlite3.connect(app.config["TEST_RBAC_DB"]) as conn:
        row = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
    return row[0]


def _org_id(app, name="Mintora Cairo"):
    normalized = " ".join(name.split()).casefold()
    with sqlite3.connect(app.config["TEST_RBAC_DB"]) as conn:
        row = conn.execute(
            "SELECT organization_id FROM organization_name_keys WHERE normalized_name=?",
            (normalized,),
        ).fetchone()
    return row[0]


def test_registration_maps_place_to_stable_org_and_stays_pending(auth_app):
    client = auth_app.test_client()
    first = register(client)
    second = register(client, email="second@example.test", place="  MINTORA   CAIRO ")
    assert first.status_code == 202
    assert first.get_json()["status"] == "pending"
    assert second.status_code == 202
    assert _org_id(auth_app) == _org_id(auth_app, "MINTORA   CAIRO")
    with sqlite3.connect(auth_app.config["TEST_RBAC_DB"]) as conn:
        status = conn.execute(
            "SELECT status FROM users WHERE email='worker@example.test'"
        ).fetchone()[0]
        assert status == "pending"


def test_pending_user_and_wrong_place_are_rejected(auth_app):
    client = auth_app.test_client()
    register(client)
    pending = client.post(
        "/api/v2/auth/login",
        json={"email": "worker@example.test", "password": "Worker-Password-2026-Strong!",
              "place_name": "Mintora Cairo"},
    )
    wrong_place = client.post(
        "/api/v2/auth/login",
        json={"email": "worker@example.test", "password": "Worker-Password-2026-Strong!",
              "place_name": "Wrong Place"},
    )
    assert pending.status_code == 403
    assert pending.get_json()["code"] == "account_pending"
    assert wrong_place.status_code == 401
    assert wrong_place.get_json()["code"] == "invalid_credentials"


def test_platform_admin_is_the_super_admin_and_can_approve_user(auth_app):
    client = auth_app.test_client()
    register(client)
    user_id = _user_id(auth_app)
    org_id = _org_id(auth_app)
    admin_login = client.post(
        "/api/v2/auth/login",
        json={"email": "root@example.test",
              "password": "Platform-Admin-Password-2026!"},
    )
    assert admin_login.status_code == 200
    assert admin_login.get_json()["role"] == "super_admin"
    with sqlite3.connect(auth_app.config["TEST_ADMIN_DB"]) as conn:
        platform_admin_id = conn.execute(
            "SELECT id FROM platform_admins WHERE username='root@example.test'"
        ).fetchone()[0]
    with sqlite3.connect(auth_app.config["TEST_RBAC_DB"]) as conn:
        mirrored = conn.execute(
            "SELECT id FROM users WHERE email='root@example.test'"
        ).fetchone()
        assert mirrored[0] == platform_admin_id
    pending_queue = client.get("/api/v2/admin/users")
    assert pending_queue.status_code == 200
    assert [item["id"] for item in pending_queue.get_json()["users"]] == [user_id]
    approved = client.post(
        f"/api/v2/admin/users/{user_id}/approve",
        json={"role_key": "organization_admin", "organization_id": org_id},
    )
    assert approved.status_code == 200
    assert client.post(
        "/api/v2/auth/login",
        json={"email": "worker@example.test",
              "password": "Worker-Password-2026-Strong!",
              "place_name": "Mintora Cairo"},
    ).status_code == 200


def test_forgot_password_is_generic_and_stores_only_hash(auth_app, monkeypatch):
    client = auth_app.test_client()
    register(client)
    delivered = {}
    monkeypatch.setattr(auth, "_send_reset_email",
                        lambda email, token: delivered.update(email=email, token=token) or True)
    known = client.post(
        "/api/v2/auth/forgot-password",
        json={"email": "worker@example.test", "place_name": "Mintora Cairo"},
    )
    unknown = client.post(
        "/api/v2/auth/forgot-password",
        json={"email": "nobody@example.test", "place_name": "Mintora Cairo"},
    )
    assert known.status_code == unknown.status_code == 202
    assert known.get_json() == unknown.get_json()
    token_hash = hashlib.sha256(delivered["token"].encode()).hexdigest()
    with sqlite3.connect(auth_app.config["TEST_RBAC_DB"]) as conn:
        stored = conn.execute(
            "SELECT token_hash FROM password_reset_tokens WHERE token_hash=?",
            (token_hash,),
        ).fetchone()
        raw_matches = conn.execute(
            "SELECT 1 FROM password_reset_tokens WHERE token_hash=?",
            (delivered["token"],),
        ).fetchone()
    assert stored is not None
    assert raw_matches is None


def test_reset_token_is_one_time_and_revokes_existing_sessions(auth_app, monkeypatch):
    client = auth_app.test_client()
    register(client)
    monkeypatch.setattr(auth, "_send_reset_email",
                        lambda email, token: setattr(auth, "_test_token", token) or True)
    client.post(
        "/api/v2/auth/forgot-password",
        json={"email": "worker@example.test", "place_name": "Mintora Cairo"},
    )
    token = auth._test_token
    admin_client = auth_app.test_client()
    admin_client.post(
        "/api/v2/auth/login",
        json={"email": "root@example.test",
              "password": "Platform-Admin-Password-2026!"},
    )
    admin_client.post(
        "/api/v2/admin/users/" + _user_id(auth_app) + "/approve",
        json={"role_key": "organization_admin", "organization_id": _org_id(auth_app)},
    )
    user_client = auth_app.test_client()
    user_client.post(
        "/api/v2/auth/login",
        json={"email": "worker@example.test",
              "password": "Worker-Password-2026-Strong!",
              "place_name": "Mintora Cairo"},
    )
    reset_client = auth_app.test_client()
    changed = reset_client.post(
        "/api/v2/auth/reset-password",
        json={"token": token, "new_password": "Replacement-Password-2026!"},
    )
    reused = reset_client.post(
        "/api/v2/auth/reset-password",
        json={"token": token, "new_password": "Another-Replacement-2026!"},
    )
    assert changed.status_code == 200
    assert changed.get_json()["reauthentication_required"] is True
    assert reused.status_code == 400
    assert user_client.get("/api/v2/auth/session").get_json()["authenticated"] is False
    with sqlite3.connect(auth_app.config["TEST_RBAC_DB"]) as conn:
        password_hash = conn.execute(
            "SELECT password_hash FROM users WHERE email='worker@example.test'"
        ).fetchone()[0]
        assert check_password_hash(password_hash, "Replacement-Password-2026!")


def test_expired_reset_token_is_rejected(auth_app, monkeypatch):
    client = auth_app.test_client()
    register(client)
    monkeypatch.setattr(auth, "_send_reset_email",
                        lambda email, token: setattr(auth, "_test_token", token) or True)
    client.post(
        "/api/v2/auth/forgot-password",
        json={"email": "worker@example.test", "place_name": "Mintora Cairo"},
    )
    token = auth._test_token
    with sqlite3.connect(auth_app.config["TEST_RBAC_DB"]) as conn:
        conn.execute(
            "UPDATE password_reset_tokens SET expires_at='2000-01-01T00:00:00+00:00'"
        )
    response = client.post(
        "/api/v2/auth/reset-password",
        json={"token": token, "new_password": "Replacement-Password-2026!"},
    )
    assert response.status_code == 400
    assert response.get_json()["code"] == "invalid_or_expired_token"


def test_forgot_password_rate_limit_is_generic(auth_app, monkeypatch):
    client = auth_app.test_client()
    register(client)
    deliveries = []
    monkeypatch.setattr(auth, "_send_reset_email",
                        lambda email, token: deliveries.append(token) or True)
    responses = [
        client.post(
            "/api/v2/auth/forgot-password",
            json={"email": "worker@example.test", "place_name": "Mintora Cairo"},
        )
        for _ in range(7)
    ]
    assert all(response.status_code == 202 for response in responses)
    assert len(deliveries) == 5



def test_platform_admin_password_reset_updates_same_identity_and_revokes_session(auth_app, monkeypatch):
    client = auth_app.test_client()
    login = client.post(
        "/api/v2/auth/login",
        json={"email": "root@example.test",
              "password": "Platform-Admin-Password-2026!"},
    )
    assert login.status_code == 200
    delivered = {}
    monkeypatch.setattr(
        auth, "_send_reset_email",
        lambda email, token: delivered.update(email=email, token=token) or True,
    )
    client.post(
        "/api/v2/auth/forgot-password",
        json={"email": "root@example.test", "place_name": ""},
    )
    changed = client.post(
        "/api/v2/auth/reset-password",
        json={"token": delivered["token"],
              "new_password": "New-Platform-Admin-Password-2026!"},
    )
    assert changed.status_code == 200
    assert client.get("/api/v2/auth/session").get_json()["authenticated"] is False
    assert authenticate_platform_admin(
        auth_app.config["TEST_ADMIN_DB"], "root@example.test",
        "Platform-Admin-Password-2026!",
    ) is None
    assert authenticate_platform_admin(
        auth_app.config["TEST_ADMIN_DB"], "root@example.test",
        "New-Platform-Admin-Password-2026!",
    ) is not None


def test_approval_enforces_location_and_department_scope(auth_app):
    client = auth_app.test_client()
    register(client)
    user_id = _user_id(auth_app)
    org_id = _org_id(auth_app)
    import mintora_rbac as rbac

    location_id = rbac.create_location(
        auth_app.config["TEST_RBAC_DB"], org_id, "Main Branch", "main-branch",
    )
    department_id = rbac.create_department(
        auth_app.config["TEST_RBAC_DB"], org_id, location_id, "Operations", "operations",
    )
    client.post(
        "/api/v2/auth/login",
        json={"email": "root@example.test",
              "password": "Platform-Admin-Password-2026!"},
    )
    invalid = client.post(
        f"/api/v2/admin/users/{user_id}/approve",
        json={"role_key": "client_worker", "organization_id": org_id,
              "location_id": location_id, "department_id": "not-this-department"},
    )
    assert invalid.status_code == 400
    with sqlite3.connect(auth_app.config["TEST_RBAC_DB"]) as conn:
        assert conn.execute("SELECT status FROM users WHERE id=?", (user_id,)).fetchone()[0] == "pending"
    valid = client.post(
        f"/api/v2/admin/users/{user_id}/approve",
        json={"role_key": "client_worker", "organization_id": org_id,
              "location_id": location_id, "department_id": department_id},
    )
    assert valid.status_code == 200
    with sqlite3.connect(auth_app.config["TEST_RBAC_DB"]) as conn:
        assignment = conn.execute(
            """SELECT r.role_key,ur.organization_id,ur.location_id,ur.department_id
               FROM user_roles ur JOIN roles r ON r.id=ur.role_id WHERE ur.user_id=?""",
            (user_id,),
        ).fetchone()
        assert assignment == ("client_worker", org_id, location_id, department_id)


def test_organization_admin_cannot_approve_users(auth_app):
    client = auth_app.test_client()
    register(client)
    user_id = _user_id(auth_app)
    org_id = _org_id(auth_app)
    client.post(
        "/api/v2/auth/login",
        json={"email": "root@example.test",
              "password": "Platform-Admin-Password-2026!"},
    )
    client.post(
        f"/api/v2/admin/users/{user_id}/approve",
        json={"role_key": "organization_admin", "organization_id": org_id},
    )
    client.post(
        "/api/v2/auth/logout",
    )
    # A normal user session is not a platform-admin session.
    client.post(
        "/api/v2/auth/login",
        json={"email": "worker@example.test",
              "password": "Worker-Password-2026-Strong!",
              "place_name": "Mintora Cairo"},
    )
    denied = client.post(
        f"/api/v2/admin/users/{user_id}/approve",
        json={"role_key": "organization_admin", "organization_id": org_id},
    )
    assert denied.status_code == 403


def test_platform_admin_can_migrate_legacy_identity_to_explicit_rbac_scope(auth_app):
    import mintora_tenants
    import mintora_rbac as rbac

    client = auth_app.test_client()
    assert register(client, email="bootstrap@example.test").status_code == 202
    legacy = mintora_tenants.provision_tenant(
        auth_app.config["TEST_LEGACY_REGISTRY"],
        str(__import__("pathlib").Path(auth_app.config["TEST_LEGACY_REGISTRY"]).parent / "legacy-tenants"),
        "Old Tenant", "legacy-owner@example.test", "Legacy-Owner-Password-2026!",
    )
    org_id = _org_id(auth_app)
    location_id = rbac.create_location(
        auth_app.config["TEST_RBAC_DB"], org_id, "Migrated Branch", "migrated-branch",
    )
    department_id = rbac.create_department(
        auth_app.config["TEST_RBAC_DB"], org_id, location_id,
        "Migrated Department", "migrated-department",
    )
    login = client.post("/api/v2/auth/login", json={
        "email": "root@example.test", "password": "Platform-Admin-Password-2026!",
    })
    assert login.status_code == 200

    queue = client.get("/api/v2/admin/legacy-users")
    assert queue.status_code == 200
    assert any(row["legacy_user_id"] == legacy["user_id"] for row in queue.get_json()["users"])

    migrated = client.post(
        f"/api/v2/admin/legacy-users/{legacy['tenant_id']}/{legacy['user_id']}/migrate",
        json={"role_key": "client_worker", "organization_id": org_id,
              "location_id": location_id, "department_id": department_id},
    )
    assert migrated.status_code == 201, migrated.get_json()
    assert migrated.get_json()["legacy_sessions_revoked"] is True

    # The copied password hash permits the user to enter only through the new RBAC login.
    user_login = client.post("/api/v2/auth/login", json={
        "email": "legacy-owner@example.test",
        "password": "Legacy-Owner-Password-2026!",
        "place_name": "Mintora Cairo",
    })
    assert user_login.status_code == 200, user_login.get_json()
    assert user_login.get_json()["role"] == "client_worker"

    with sqlite3.connect(auth_app.config["TEST_LEGACY_REGISTRY"]) as conn:
        token_version = conn.execute(
            "SELECT token_version FROM tenant_users WHERE id=?", (legacy["user_id"],)
        ).fetchone()[0]
    assert token_version == 1



def test_scoped_offices_are_bound_to_their_organization_branch_and_department(auth_app):
    import mintora_rbac as rbac

    db_path = auth_app.config["TEST_RBAC_DB"]
    alpha = rbac.create_organization(db_path, "Organization Alpha", "organization-alpha")
    beta = rbac.create_organization(db_path, "Organization Beta", "organization-beta")
    alpha_north = rbac.create_location(db_path, alpha, "Alpha North", "alpha-north")
    alpha_south = rbac.create_location(db_path, alpha, "Alpha South", "alpha-south")
    beta_east = rbac.create_location(db_path, beta, "Beta East", "beta-east")
    alpha_north_ops = rbac.create_department(
        db_path, alpha, alpha_north, "North Operations", "north-operations",
    )
    alpha_south_ops = rbac.create_department(
        db_path, alpha, alpha_south, "South Operations", "south-operations",
    )
    beta_east_ops = rbac.create_department(
        db_path, beta, beta_east, "East Operations", "east-operations",
    )
    # Rebuild normalized organization-name keys after direct synthetic fixture inserts.
    with auth_app.app_context():
        auth._init_auth_tables()

    password = "Scoped-Office-Password-2026!"
    def make_user(email, role, organization_id, location_id=None, department_id=None):
        user_id = rbac.create_pending_user(
            db_path, email, email, password,
            organization_id=organization_id, location_id=location_id,
            department_id=department_id,
        )
        rbac.assign_role(
            db_path, user_id, role, organization_id=organization_id,
            location_id=location_id, department_id=department_id,
        )
        with sqlite3.connect(db_path) as conn:
            conn.execute("UPDATE users SET status='active' WHERE id=?", (user_id,))
        return email

    users = {
        "alpha_admin": make_user("alpha-admin@example.test", "organization_admin", alpha),
        "north_manager": make_user(
            "north-manager@example.test", "location_manager", alpha, alpha_north,
        ),
        "north_worker": make_user(
            "north-worker@example.test", "client_worker", alpha, alpha_north, alpha_north_ops,
        ),
        "beta_admin": make_user("beta-admin@example.test", "organization_admin", beta),
    }

    clients = {}
    for key, email in users.items():
        client = auth_app.test_client()
        place = "Organization Beta" if key == "beta_admin" else "Organization Alpha"
        response = client.post("/api/v2/auth/login", json={
            "email": email, "password": password, "place_name": place,
        })
        assert response.status_code == 200, response.get_json()
        clients[key] = client

    def create_office(client, title, slug, organization_id, location_id, department_id, **extra):
        return client.post("/api/v2/scoped/offices", json={
            "title": title, "slug": slug, "specialty": "Operations",
            "organization_id": organization_id, "location_id": location_id,
            "department_id": department_id, **extra,
        })

    north = create_office(
        clients["north_manager"], "North Office", "north-office",
        alpha, alpha_north, alpha_north_ops,
    )
    assert north.status_code == 201, north.get_json()
    north_id = north.get_json()["office_id"]
    assert north.get_json()["location_id"] == alpha_north
    assert north.get_json()["department_id"] == alpha_north_ops

    wrong_branch = create_office(
        clients["north_manager"], "South Office", "south-office",
        alpha, alpha_south, alpha_south_ops,
    )
    assert wrong_branch.status_code == 403
    cross_organization = create_office(
        clients["north_manager"], "Foreign Office", "foreign-office",
        beta, beta_east, beta_east_ops,
    )
    assert cross_organization.status_code == 403

    south = create_office(
        clients["alpha_admin"], "South Office", "south-office",
        alpha, alpha_south, alpha_south_ops,
    )
    east = create_office(
        clients["beta_admin"], "East Office", "east-office",
        beta, beta_east, beta_east_ops,
    )
    assert south.status_code == east.status_code == 201
    south_id, east_id = south.get_json()["office_id"], east.get_json()["office_id"]

    def office_ids(client):
        response = client.get("/api/v2/scoped/offices")
        assert response.status_code == 200, response.get_json()
        return {row["office_id"] for row in response.get_json()["offices"]}

    assert office_ids(clients["north_manager"]) == {north_id}
    assert office_ids(clients["north_worker"]) == {north_id}
    assert office_ids(clients["alpha_admin"]) == {north_id, south_id}
    assert office_ids(clients["beta_admin"]) == {east_id}

    worker_escalation = create_office(
        clients["north_worker"], "Injected Office", "injected-office",
        alpha, alpha_north, alpha_north_ops,
        role="super_admin", actor_id="forged-platform-actor",
    )
    assert worker_escalation.status_code == 403

    platform = auth_app.test_client()
    login = platform.post("/api/v2/auth/login", json={
        "email": "root@example.test", "password": "Platform-Admin-Password-2026!",
    })
    assert login.status_code == 200
    assert office_ids(platform) == {north_id, south_id, east_id}

    with sqlite3.connect(db_path) as conn:
        stored = conn.execute(
            "SELECT organization_id,location_id,department_id FROM office_scope WHERE office_id=?",
            (north_id,),
        ).fetchone()
    assert tuple(stored) == (alpha, alpha_north, alpha_north_ops)
