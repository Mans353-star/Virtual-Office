"""Direct API tests for RBAC scope isolation and default-deny authorization."""
import sqlite3

import pytest
from flask import Flask

import mintora_auth_v2 as auth
import mintora_rbac as rbac
from platform_admin_store import bootstrap_platform_admin, init_platform_admin_db


@pytest.fixture
def scoped_app(tmp_path):
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="scope-tests-secret-key-long-enough")
    admin_db = str(tmp_path / "platform-admin.sqlite3")
    rbac_db = str(tmp_path / "rbac.sqlite3")
    init_platform_admin_db(admin_db)
    bootstrap_platform_admin(admin_db, "root@example.test", "Root-Password-2026!")
    auth.register_auth_v2(app, rbac_db, admin_db)
    app.config["TEST_RBAC_DB"] = rbac_db
    app.config["TEST_ADMIN_DB"] = admin_db

    client = app.test_client()
    for email in ("org@example.test", "manager@example.test", "worker@example.test"):
        response = client.post("/api/v2/auth/register", json={
            "email": email, "display_name": email.split("@")[0],
            "password": "Strong-Password-2026!A", "place_name": "Mintora Cairo",
        })
        assert response.status_code == 202
    with app.app_context():
        org_id = auth._resolve_or_create_org("Mintora Cairo")
    location_a = rbac.create_location(rbac_db, org_id, "Branch Alpha", "branch-alpha")
    location_b = rbac.create_location(rbac_db, org_id, "Branch Beta", "branch-beta")
    department_a = rbac.create_department(rbac_db, org_id, location_a, "Sales", "sales")
    department_b = rbac.create_department(rbac_db, org_id, location_a, "Support", "support")
    department_c = rbac.create_department(rbac_db, org_id, location_b, "Operations", "operations")
    with sqlite3.connect(admin_db) as conn:
        actor_id = conn.execute(
            "SELECT id FROM platform_admins WHERE username='root@example.test'"
        ).fetchone()[0]
    with sqlite3.connect(rbac_db) as conn:
        ids = {email: conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()[0]
               for email in ("org@example.test", "manager@example.test", "worker@example.test")}
    with app.app_context():
        auth.approve_pending_user(
            ids["org@example.test"], role_key="organization_admin",
            organization_id=org_id, location_id=None, department_id=None,
            actor_admin_id=actor_id,
        )
        auth.approve_pending_user(
            ids["manager@example.test"], role_key="location_manager",
            organization_id=org_id, location_id=location_a, department_id=None,
            actor_admin_id=actor_id,
        )
        auth.approve_pending_user(
            ids["worker@example.test"], role_key="client_worker",
            organization_id=org_id, location_id=location_a, department_id=department_a,
            actor_admin_id=actor_id,
        )
    return {
        "app": app, "db": rbac_db, "org": org_id, "loc_a": location_a,
        "loc_b": location_b, "dept_a": department_a, "dept_b": department_b,
        "dept_c": department_c, "ids": ids,
    }


def _login(app, email):
    client = app.test_client()
    response = client.post("/api/v2/auth/login", json={
        "email": email, "password": "Strong-Password-2026!A",
        "place_name": "Mintora Cairo",
    })
    assert response.status_code == 200, response.get_json()
    return client


def _create_record(client, org, location, department, title):
    response = client.post("/api/v2/scoped/records", json={
        "organization_id": org, "location_id": location,
        "department_id": department, "payload": {"title": title},
    })
    assert response.status_code == 201, response.get_json()
    return response.get_json()["record_id"]


def test_location_manager_cannot_read_or_list_another_branch(scoped_app):
    org_admin = _login(scoped_app["app"], "org@example.test")
    foreign_record = _create_record(
        org_admin, scoped_app["org"], scoped_app["loc_b"],
        scoped_app["dept_c"], "Branch Beta private",
    )
    manager = _login(scoped_app["app"], "manager@example.test")
    direct = manager.get(f"/api/v2/scoped/records/{foreign_record}")
    assert direct.status_code == 403
    listing = manager.get("/api/v2/scoped/records")
    assert listing.status_code == 200
    assert foreign_record not in {item["id"] for item in listing.get_json()["records"]}
    with sqlite3.connect(scoped_app["db"]) as conn:
        denied = conn.execute(
            """SELECT COUNT(*) FROM audit_logs
               WHERE actor_user_id=? AND action='scoped_record_read_denied'
                 AND outcome='denied' AND resource_id=?""",
            (scoped_app["ids"]["manager@example.test"], foreign_record),
        ).fetchone()[0]
    assert denied == 1


def test_worker_cannot_read_or_list_another_department_in_same_branch(scoped_app):
    org_admin = _login(scoped_app["app"], "org@example.test")
    foreign_record = _create_record(
        org_admin, scoped_app["org"], scoped_app["loc_a"],
        scoped_app["dept_b"], "Support department private",
    )
    worker = _login(scoped_app["app"], "worker@example.test")
    direct = worker.get(f"/api/v2/scoped/records/{foreign_record}")
    assert direct.status_code == 403
    listing = worker.get("/api/v2/scoped/records")
    assert listing.status_code == 200
    assert foreign_record not in {item["id"] for item in listing.get_json()["records"]}
    with sqlite3.connect(scoped_app["db"]) as conn:
        denied = conn.execute(
            """SELECT COUNT(*) FROM audit_logs
               WHERE actor_user_id=? AND action='scoped_record_read_denied'
                 AND outcome='denied' AND resource_id=?""",
            (scoped_app["ids"]["worker@example.test"], foreign_record),
        ).fetchone()[0]
    assert denied == 1


def test_organization_scope_rejects_cross_organization_record_ids(scoped_app):
    other_org = rbac.create_organization(
        scoped_app["db"], "Other Organization", "other-organization"
    )
    other_location = rbac.create_location(
        scoped_app["db"], other_org, "Other Branch", "other-branch"
    )
    other_department = rbac.create_department(
        scoped_app["db"], other_org, other_location, "Other Team", "other-team"
    )
    record_id = "foreign-organization-record"
    with sqlite3.connect(scoped_app["db"]) as conn:
        conn.execute(
            """INSERT INTO scoped_records
               (id,organization_id,location_id,department_id,payload_json,created_by,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (record_id, other_org, other_location, other_department,
             '{"title":"private to another organization"}',
             scoped_app["ids"]["org@example.test"], "2026-12-26T00:00:00+00:00"),
        )
    org_admin = _login(scoped_app["app"], "org@example.test")
    response = org_admin.get(f"/api/v2/scoped/records/{record_id}")
    assert response.status_code == 403
    with sqlite3.connect(scoped_app["db"]) as conn:
        audit = conn.execute(
            """SELECT outcome,details_json FROM audit_logs
               WHERE action='scoped_record_read_denied' AND resource_id=?""",
            (record_id,),
        ).fetchone()
    assert audit is not None and audit[0] == "denied"
    assert other_org in audit[1]


def test_scoped_create_rejects_foreign_branch_and_department_with_audit(scoped_app):
    manager = _login(scoped_app["app"], "manager@example.test")
    response = manager.post("/api/v2/scoped/records", json={
        "organization_id": scoped_app["org"],
        "location_id": scoped_app["loc_b"],
        "department_id": scoped_app["dept_c"],
        "payload": {"title": "must not be created"},
    })
    assert response.status_code == 403
    worker = _login(scoped_app["app"], "worker@example.test")
    response = worker.post("/api/v2/scoped/records", json={
        "organization_id": scoped_app["org"],
        "location_id": scoped_app["loc_a"],
        "department_id": scoped_app["dept_b"],
        "payload": {"title": "must not be created"},
    })
    assert response.status_code == 403
    with sqlite3.connect(scoped_app["db"]) as conn:
        rows = conn.execute(
            """SELECT actor_user_id,action,outcome FROM audit_logs
               WHERE action='scoped_record_create_denied' ORDER BY id DESC LIMIT 2"""
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM scoped_records").fetchone()[0]
    assert len(rows) == 2
    assert {row[2] for row in rows} == {"denied"}
    assert total == 0


def test_auth_public_exemptions_are_exact_and_private_auth_paths_default_deny(scoped_app):
    client = scoped_app["app"].test_client()
    assert client.post("/api/v2/auth/register", json={}).status_code == 400
    assert client.post("/api/v2/auth/logout").status_code == 401
    assert client.get("/api/v2/admin/users").status_code == 401



def _platform_login(app):
    client = app.test_client()
    response = client.post("/api/v2/auth/login", json={
        "email": "root@example.test", "password": "Root-Password-2026!",
    })
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["role"] == "super_admin"
    return client


def test_four_role_permission_matrix_and_platform_wide_super_admin_access(scoped_app):
    # The platform administrator is the same Super Admin identity and is the
    # only principal allowed to cross organization boundaries.
    other_org = rbac.create_organization(
        scoped_app["db"], "Second Organization", "second-organization"
    )
    other_location = rbac.create_location(
        scoped_app["db"], other_org, "Second Branch", "second-branch"
    )
    other_department = rbac.create_department(
        scoped_app["db"], other_org, other_location, "Second Team", "second-team"
    )

    org_admin = _login(scoped_app["app"], "org@example.test")
    manager = _login(scoped_app["app"], "manager@example.test")
    worker = _login(scoped_app["app"], "worker@example.test")
    platform_admin = _platform_login(scoped_app["app"])

    # Approval and platform administration remain reserved to Super Admin.
    assert platform_admin.get("/api/v2/admin/users").status_code == 200
    for client in (org_admin, manager, worker):
        assert client.get("/api/v2/admin/users").status_code == 403

    # Each tenant role is confined to its declared hierarchy.
    foreign_org_response = org_admin.post("/api/v2/scoped/records", json={
        "organization_id": other_org, "location_id": other_location,
        "department_id": other_department, "payload": {"title": "foreign"},
    })
    assert foreign_org_response.status_code == 403

    branch_response = manager.post("/api/v2/scoped/records", json={
        "organization_id": scoped_app["org"], "location_id": scoped_app["loc_b"],
        "department_id": scoped_app["dept_c"], "payload": {"title": "foreign branch"},
    })
    assert branch_response.status_code == 403

    department_response = worker.post("/api/v2/scoped/records", json={
        "organization_id": scoped_app["org"], "location_id": scoped_app["loc_a"],
        "department_id": scoped_app["dept_b"], "payload": {"title": "foreign department"},
    })
    assert department_response.status_code == 403

    # Super Admin can create, read and list records across organizations.
    created = platform_admin.post("/api/v2/scoped/records", json={
        "organization_id": other_org, "location_id": other_location,
        "department_id": other_department, "payload": {"title": "platform-wide"},
    })
    assert created.status_code == 201, created.get_json()
    record_id = created.get_json()["record_id"]
    assert platform_admin.get(f"/api/v2/scoped/records/{record_id}").status_code == 200
    listing = platform_admin.get("/api/v2/scoped/records")
    assert listing.status_code == 200
    assert record_id in {row["id"] for row in listing.get_json()["records"]}

    # A tenant administrator cannot retrieve the same cross-organization record.
    assert org_admin.get(f"/api/v2/scoped/records/{record_id}").status_code == 403


def test_scoped_records_full_crud_uses_persisted_owner_for_all_four_roles(scoped_app):
    app = scoped_app["app"]
    org_admin = _login(app, "org@example.test")
    manager = _login(app, "manager@example.test")
    worker = _login(app, "worker@example.test")
    platform_admin = _platform_login(app)

    other_org = rbac.create_organization(
        scoped_app["db"], "CRUD Foreign Organization", "crud-foreign-organization"
    )
    other_location = rbac.create_location(
        scoped_app["db"], other_org, "CRUD Foreign Branch", "crud-foreign-branch"
    )
    other_department = rbac.create_department(
        scoped_app["db"], other_org, other_location, "CRUD Foreign Team", "crud-foreign-team"
    )

    # Each principal creates a record with scope persisted by the server.
    org_record = _create_record(
        org_admin, scoped_app["org"], scoped_app["loc_a"], scoped_app["dept_a"], "org-owned"
    )
    manager_record = _create_record(
        manager, scoped_app["org"], scoped_app["loc_a"], scoped_app["dept_a"], "manager-owned"
    )
    worker_record = _create_record(
        worker, scoped_app["org"], scoped_app["loc_a"], scoped_app["dept_a"], "worker-owned"
    )
    platform_record_response = platform_admin.post("/api/v2/scoped/records", json={
        "organization_id": other_org, "location_id": other_location,
        "department_id": other_department, "payload": {"title": "platform-owned"},
    })
    assert platform_record_response.status_code == 201
    platform_record = platform_record_response.get_json()["record_id"]

    # Read access is derived from the stored organization/location/department.
    assert org_admin.get(f"/api/v2/scoped/records/{org_record}").status_code == 200
    assert manager.get(f"/api/v2/scoped/records/{manager_record}").status_code == 200
    assert worker.get(f"/api/v2/scoped/records/{worker_record}").status_code == 200
    assert platform_admin.get(f"/api/v2/scoped/records/{platform_record}").status_code == 200

    # Each role can update within its scope; a worker can update only its own row.
    for client, record_id in (
        (org_admin, org_record), (manager, manager_record),
        (worker, worker_record), (platform_admin, platform_record),
    ):
        response = client.patch(
            f"/api/v2/scoped/records/{record_id}",
            json={"payload": {"title": "updated"}},
        )
        assert response.status_code == 200, response.get_json()

    # A same-department worker cannot mutate another actor's record.
    for method in ("patch", "delete"):
        response = getattr(worker, method)(
            f"/api/v2/scoped/records/{manager_record}",
            **({"json": {"payload": {"title": "forged"}}} if method == "patch" else {}),
        )
        assert response.status_code == 403

    # Cross-scope attempts are rejected based on the persisted row, not forged body scope.
    foreign_branch_record = _create_record(
        org_admin, scoped_app["org"], scoped_app["loc_b"], scoped_app["dept_c"], "foreign-branch"
    )
    assert manager.patch(
        f"/api/v2/scoped/records/{foreign_branch_record}",
        json={"organization_id": scoped_app["org"], "location_id": scoped_app["loc_a"],
              "department_id": scoped_app["dept_a"], "payload": {"title": "forged-scope"}},
    ).status_code == 403
    assert org_admin.delete(f"/api/v2/scoped/records/{platform_record}").status_code == 403
    assert worker.delete(f"/api/v2/scoped/records/{foreign_branch_record}").status_code == 403

    # Delete is independently authorized for each role, and successful mutations persist.
    for client, record_id in (
        (org_admin, org_record), (manager, manager_record),
        (worker, worker_record), (platform_admin, platform_record),
    ):
        response = client.delete(f"/api/v2/scoped/records/{record_id}")
        assert response.status_code == 200, response.get_json()
        assert client.get(f"/api/v2/scoped/records/{record_id}").status_code == 404

    with sqlite3.connect(scoped_app["db"]) as conn:
        remaining = conn.execute(
            "SELECT id,payload_json FROM scoped_records WHERE id IN (?,?,?,?)",
            (org_record, manager_record, worker_record, platform_record),
        ).fetchall()
        assert remaining == []
        denied = conn.execute(
            """SELECT COUNT(*) FROM audit_logs
               WHERE outcome='denied' AND action IN (
                 'scoped_record_update_denied','scoped_record_delete_denied'
               )"""
        ).fetchone()[0]
        assert denied >= 4


def test_scoped_identity_group_crud_uses_persisted_user_scope_for_all_roles(scoped_app):
    app = scoped_app["app"]
    org_admin = _login(app, "org@example.test")
    manager = _login(app, "manager@example.test")
    worker = _login(app, "worker@example.test")
    platform_admin = _platform_login(app)

    # Read/list: each principal sees only its authoritative hierarchy; workers see self only.
    assert org_admin.get("/api/v2/scoped/users").status_code == 200
    manager_rows = manager.get("/api/v2/scoped/users").get_json()["users"]
    assert all(row["organization_id"] == scoped_app["org"] for row in manager_rows)
    worker_rows = worker.get("/api/v2/scoped/users").get_json()["users"]
    assert {row["id"] for row in worker_rows} == {scoped_app["ids"]["worker@example.test"]}
    assert platform_admin.get("/api/v2/scoped/users").status_code == 200

    # Organization Admin creates a user only in its organization.
    created_org = org_admin.post("/api/v2/scoped/users", json={
        "email": "new-worker-org@example.test", "display_name": "Org Worker",
        "password": "New-Strong-Password-2026!", "role_key": "client_worker",
        "organization_id": scoped_app["org"], "location_id": scoped_app["loc_a"],
        "department_id": scoped_app["dept_a"],
    })
    assert created_org.status_code == 201, created_org.get_json()
    org_user_id = created_org.get_json()["user_id"]
    created_org_other_branch = org_admin.post("/api/v2/scoped/users", json={
        "email": "new-worker-other-branch@example.test", "display_name": "Other Branch Worker",
        "password": "New-Strong-Password-2026!", "role_key": "client_worker",
        "organization_id": scoped_app["org"], "location_id": scoped_app["loc_b"],
        "department_id": scoped_app["dept_c"],
    })
    assert created_org_other_branch.status_code == 201, created_org_other_branch.get_json()
    other_branch_user_id = created_org_other_branch.get_json()["user_id"]

    # Location Manager can create only workers in the assigned branch.
    created_manager = manager.post("/api/v2/scoped/users", json={
        "email": "new-worker-manager@example.test", "display_name": "Branch Worker",
        "password": "New-Strong-Password-2026!", "role_key": "client_worker",
        "organization_id": scoped_app["org"], "location_id": scoped_app["loc_a"],
        "department_id": scoped_app["dept_b"],
    })
    assert created_manager.status_code == 201, created_manager.get_json()
    manager_user_id = created_manager.get_json()["user_id"]

    # Worker cannot create users, including forged scope values.
    denied_create = worker.post("/api/v2/scoped/users", json={
        "email": "forged-worker@example.test", "display_name": "Forged",
        "password": "New-Strong-Password-2026!", "role_key": "client_worker",
        "organization_id": scoped_app["org"], "location_id": scoped_app["loc_a"],
        "department_id": scoped_app["dept_b"],
    })
    assert denied_create.status_code == 403

    # Platform Admin can create a user in another organization.
    other_org = rbac.create_organization(scoped_app["db"], "Identity Other Org", "identity-other-org")
    other_location = rbac.create_location(scoped_app["db"], other_org, "Identity Branch", "identity-branch")
    other_department = rbac.create_department(scoped_app["db"], other_org, other_location, "Identity Team", "identity-team")
    created_platform = platform_admin.post("/api/v2/scoped/users", json={
        "email": "platform-created@example.test", "display_name": "Platform Created",
        "password": "New-Strong-Password-2026!", "role_key": "client_worker",
        "organization_id": other_org, "location_id": other_location,
        "department_id": other_department,
    })
    assert created_platform.status_code == 201, created_platform.get_json()
    platform_user_id = created_platform.get_json()["user_id"]

    # Read target rows by direct IDs; forged request fields cannot change persisted ownership.
    assert org_admin.get(f"/api/v2/scoped/users/{org_user_id}").status_code == 200
    assert manager.get(f"/api/v2/scoped/users/{manager_user_id}").status_code == 200
    assert worker.get(f"/api/v2/scoped/users/{scoped_app['ids']['worker@example.test']}").status_code == 200
    assert platform_admin.get(f"/api/v2/scoped/users/{platform_user_id}").status_code == 200
    assert org_admin.get(f"/api/v2/scoped/users/{platform_user_id}").status_code == 403
    assert manager.get(f"/api/v2/scoped/users/{org_user_id}").status_code == 200
    assert manager.get(f"/api/v2/scoped/users/{other_branch_user_id}").status_code == 403

    # Update (PATCH) and delete (soft-delete with token revocation) are scope checked.
    assert org_admin.patch(f"/api/v2/scoped/users/{org_user_id}", json={"status": "suspended"}).status_code == 200
    assert manager.patch(f"/api/v2/scoped/users/{manager_user_id}", json={"status": "suspended"}).status_code == 200
    assert platform_admin.patch(f"/api/v2/scoped/users/{platform_user_id}", json={"status": "suspended"}).status_code == 200
    assert worker.patch(f"/api/v2/scoped/users/{org_user_id}", json={"status": "disabled"}).status_code == 403
    assert worker.delete(f"/api/v2/scoped/users/{org_user_id}").status_code == 403
    assert org_admin.delete(f"/api/v2/scoped/users/{platform_user_id}").status_code == 403
    assert manager.patch(f"/api/v2/scoped/users/{other_branch_user_id}", json={"status": "disabled"}).status_code == 403
    assert manager.delete(f"/api/v2/scoped/users/{other_branch_user_id}").status_code == 403
    assert platform_admin.delete(f"/api/v2/scoped/users/{platform_user_id}").status_code == 200
    assert org_admin.delete(f"/api/v2/scoped/users/{org_user_id}").status_code == 200
    assert org_admin.delete(f"/api/v2/scoped/users/{other_branch_user_id}").status_code == 200
    assert manager.delete(f"/api/v2/scoped/users/{manager_user_id}").status_code == 200

    # Scope fields supplied by a caller cannot widen create or mutation authority.
    forged_org_create = org_admin.post("/api/v2/scoped/users", json={
        "email": "foreign-org-created@example.test", "display_name": "Foreign",
        "password": "New-Strong-Password-2026!", "role_key": "client_worker",
        "organization_id": other_org, "location_id": other_location,
        "department_id": other_department,
    })
    assert forged_org_create.status_code == 403
    forged_branch_create = manager.post("/api/v2/scoped/users", json={
        "email": "foreign-branch-created@example.test", "display_name": "Foreign Branch",
        "password": "New-Strong-Password-2026!", "role_key": "client_worker",
        "organization_id": scoped_app["org"], "location_id": scoped_app["loc_b"],
        "department_id": scoped_app["dept_c"],
    })
    assert forged_branch_create.status_code == 403

    with sqlite3.connect(scoped_app["db"]) as conn:
        status = conn.execute("SELECT status,token_version FROM users WHERE id=?", (platform_user_id,)).fetchone()
        denied = conn.execute(
            """SELECT COUNT(*) FROM audit_logs WHERE outcome='denied'
               AND action IN ('user_get_denied','user_patch_denied','user_delete_denied','user_create_denied')"""
        ).fetchone()[0]
    assert status[0] == "disabled" and status[1] >= 2
    assert denied >= 4


def _create_office(client, organization_id, location_id, department_id, slug):
    response = client.post("/api/v2/scoped/offices", json={
        "title": f"Office {slug}", "slug": slug, "specialty": "Operations",
        "organization_id": organization_id, "location_id": location_id,
        "department_id": department_id,
    })
    assert response.status_code == 201, response.get_json()
    return response.get_json()["office_id"]


def test_scoped_offices_full_role_crud_and_scope_bypass_attempts(scoped_app):
    app = scoped_app["app"]
    org_admin = _login(app, "org@example.test")
    manager = _login(app, "manager@example.test")
    worker = _login(app, "worker@example.test")
    platform_admin = _platform_login(app)

    other_org = rbac.create_organization(
        scoped_app["db"], "Offices Foreign Organization", "offices-foreign-organization"
    )
    other_location = rbac.create_location(
        scoped_app["db"], other_org, "Foreign Branch", "offices-foreign-branch"
    )
    other_department = rbac.create_department(
        scoped_app["db"], other_org, other_location, "Foreign Team", "offices-foreign-team"
    )

    org_office = _create_office(
        org_admin, scoped_app["org"], scoped_app["loc_a"], scoped_app["dept_a"], "org-office"
    )
    assert org_admin.get(f"/api/v2/scoped/offices/{org_office}").status_code == 200
    assert org_admin.patch(
        f"/api/v2/scoped/offices/{org_office}", json={"title": "Org Office Updated"}
    ).status_code == 200
    assert org_admin.delete(f"/api/v2/scoped/offices/{org_office}").get_json()["status"] == "disabled"

    manager_office = _create_office(
        manager, scoped_app["org"], scoped_app["loc_a"], scoped_app["dept_b"], "manager-office"
    )
    assert manager.get(f"/api/v2/scoped/offices/{manager_office}").status_code == 200
    assert manager.patch(
        f"/api/v2/scoped/offices/{manager_office}", json={"specialty": "Branch Support"}
    ).status_code == 200
    assert manager.delete(f"/api/v2/scoped/offices/{manager_office}").status_code == 200

    worker_office = _create_office(
        org_admin, scoped_app["org"], scoped_app["loc_a"], scoped_app["dept_a"], "worker-visible"
    )
    other_department_office = _create_office(
        org_admin, scoped_app["org"], scoped_app["loc_a"], scoped_app["dept_b"], "other-dept"
    )
    assert worker.get(f"/api/v2/scoped/offices/{worker_office}").status_code == 200
    assert worker.get(f"/api/v2/scoped/offices/{other_department_office}").status_code == 403
    assert worker.patch(
        f"/api/v2/scoped/offices/{worker_office}", json={"title": "forged"}
    ).status_code == 403
    assert worker.delete(f"/api/v2/scoped/offices/{worker_office}").status_code == 403
    assert worker.post("/api/v2/scoped/offices", json={
        "title": "Worker Office", "slug": "worker-office", "specialty": "Ops",
        "organization_id": scoped_app["org"], "location_id": scoped_app["loc_a"],
        "department_id": scoped_app["dept_a"],
    }).status_code == 403
    worker_list = worker.get("/api/v2/scoped/offices").get_json()["offices"]
    assert {row["office_id"] for row in worker_list} == {worker_office}

    platform_office = _create_office(
        platform_admin, other_org, other_location, other_department, "platform-office"
    )
    assert platform_admin.get(f"/api/v2/scoped/offices/{platform_office}").status_code == 200
    assert platform_admin.patch(
        f"/api/v2/scoped/offices/{platform_office}", json={"status": "suspended"}
    ).status_code == 200
    assert platform_admin.delete(f"/api/v2/scoped/offices/{platform_office}").status_code == 200

    assert org_admin.get(f"/api/v2/scoped/offices/{platform_office}").status_code == 403
    assert org_admin.post("/api/v2/scoped/offices", json={
        "title": "Foreign", "slug": "org-forged-foreign", "specialty": "Ops",
        "organization_id": other_org, "location_id": other_location,
        "department_id": other_department,
    }).status_code == 403
    assert manager.post("/api/v2/scoped/offices", json={
        "title": "Foreign Branch", "slug": "manager-forged-branch", "specialty": "Ops",
        "organization_id": scoped_app["org"], "location_id": scoped_app["loc_b"],
        "department_id": scoped_app["dept_c"],
    }).status_code == 403
    assert manager.get(f"/api/v2/scoped/offices/{other_department_office}").status_code == 200
    assert manager.patch(
        f"/api/v2/scoped/offices/{worker_office}",
        json={"organization_id": other_org, "location_id": other_location,
              "department_id": other_department, "title": "Scope takeover"},
    ).status_code == 403
    with sqlite3.connect(scoped_app["db"]) as conn:
        owner = conn.execute(
            "SELECT organization_id,location_id,department_id,status FROM office_scope WHERE office_id=?",
            (worker_office,),
        ).fetchone()
        denied = conn.execute(
            """SELECT COUNT(*) FROM audit_logs WHERE outcome='denied'
               AND action IN ('office_create_denied','office_read_denied',
                              'office_update_denied','office_delete_denied')"""
        ).fetchone()[0]
    assert owner[:3] == (scoped_app["org"], scoped_app["loc_a"], scoped_app["dept_a"])
    assert denied >= 6


def test_scoped_office_list_isolated_by_org_location_and_department(scoped_app):
    app = scoped_app["app"]
    org_admin = _login(app, "org@example.test")
    manager = _login(app, "manager@example.test")
    worker = _login(app, "worker@example.test")
    other_org = rbac.create_organization(
        scoped_app["db"], "Office List Other Org", "office-list-other-org"
    )
    other_location = rbac.create_location(scoped_app["db"], other_org, "Other Branch", "office-list-branch")
    other_department = rbac.create_department(
        scoped_app["db"], other_org, other_location, "Other Team", "office-list-team"
    )
    same_branch_other_dept = _create_office(
        org_admin, scoped_app["org"], scoped_app["loc_a"], scoped_app["dept_b"], "list-other-dept"
    )
    other_branch = _create_office(
        org_admin, scoped_app["org"], scoped_app["loc_b"], scoped_app["dept_c"], "list-other-branch"
    )
    foreign_org = _create_office(
        _platform_login(app), other_org, other_location, other_department, "list-foreign-org"
    )
    assert same_branch_other_dept in {
        row["office_id"] for row in manager.get("/api/v2/scoped/offices").get_json()["offices"]
    }
    assert other_branch not in {
        row["office_id"] for row in manager.get("/api/v2/scoped/offices").get_json()["offices"]
    }
    assert same_branch_other_dept not in {
        row["office_id"] for row in worker.get("/api/v2/scoped/offices").get_json()["offices"]
    }
    assert other_branch not in {
        row["office_id"] for row in worker.get("/api/v2/scoped/offices").get_json()["offices"]
    }
    assert foreign_org not in {
        row["office_id"] for row in org_admin.get("/api/v2/scoped/offices").get_json()["offices"]
    }


def test_scoped_office_child_resources_roles_history_and_approval(scoped_app):
    app = scoped_app["app"]
    org_admin = _login(app, "org@example.test")
    manager = _login(app, "manager@example.test")
    worker = _login(app, "worker@example.test")
    office_id = _create_office(
        org_admin, scoped_app["org"], scoped_app["loc_a"],
        scoped_app["dept_a"], "child-resource-office",
    )

    logic = manager.post(
        f"/api/v2/scoped/offices/{office_id}/resources/logic_binding",
        json={"resource_key": "routing", "payload": {"mode": "department", "enabled": True}},
    )
    assert logic.status_code == 201, logic.get_json()
    logic_id = logic.get_json()["resource"]["resource_id"]
    changed = manager.patch(
        f"/api/v2/scoped/offices/{office_id}/resources/logic_binding/{logic_id}",
        json={"payload": {"mode": "department", "enabled": False}},
    )
    assert changed.status_code == 200, changed.get_json()
    history = manager.get(
        f"/api/v2/scoped/offices/{office_id}/resources/logic_binding/{logic_id}/history"
    )
    assert history.status_code == 200
    assert [item["version"] for item in history.get_json()["history"]] == [1, 2]

    draft = manager.post(
        f"/api/v2/scoped/offices/{office_id}/resources/factory_draft",
        json={"resource_key": "initial-blueprint", "payload": {"schema_version": "1.0"}},
    )
    assert draft.status_code == 201, draft.get_json()
    draft_id = draft.get_json()["resource"]["resource_id"]
    submitted = manager.patch(
        f"/api/v2/scoped/offices/{office_id}/resources/factory_draft/{draft_id}",
        json={"status": "submitted"},
    )
    assert submitted.status_code == 200, submitted.get_json()
    denied_approval = manager.patch(
        f"/api/v2/scoped/offices/{office_id}/resources/factory_draft/{draft_id}",
        json={"status": "approved"},
    )
    assert denied_approval.status_code == 403
    approved = org_admin.patch(
        f"/api/v2/scoped/offices/{office_id}/resources/factory_draft/{draft_id}",
        json={"status": "approved"},
    )
    assert approved.status_code == 200, approved.get_json()

    agent = manager.post(
        f"/api/v2/scoped/offices/{office_id}/resources/agent_role",
        json={"resource_key": "manager", "payload": {"title": "Office Manager"}},
    )
    assert agent.status_code == 201, agent.get_json()
    assert agent.get_json()["resource"]["resource_type"] == "agent_role"

    worker_list = worker.get(
        f"/api/v2/scoped/offices/{office_id}/resources/logic_binding"
    )
    assert worker_list.status_code == 200
    assert len(worker_list.get_json()["resources"]) == 1
    worker_mutation = worker.patch(
        f"/api/v2/scoped/offices/{office_id}/resources/logic_binding/{logic_id}",
        json={"payload": {"forged": True}},
    )
    assert worker_mutation.status_code == 403

    forged = manager.patch(
        f"/api/v2/scoped/offices/{office_id}/resources/agent_role/{agent.get_json()['resource']['resource_id']}",
        json={"office_id": "another-office", "payload": {"forged": True}},
    )
    assert forged.status_code == 403

    with sqlite3.connect(scoped_app["db"]) as conn:
        versions = conn.execute(
            "SELECT COUNT(*) FROM office_owned_resource_history WHERE resource_id=?",
            (logic_id,),
        ).fetchone()[0]
        approvals = conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action='office_draft_approved' AND outcome='success'"
        ).fetchone()[0]
    assert versions == 2
    assert approvals == 1
    reference = org_admin.post(
        f"/api/v2/scoped/offices/{office_id}/resources/reference_usage",
        json={"resource_key": "task-template", "payload": {"reference": "approved-template"}},
    )
    assert reference.status_code == 201, reference.get_json()
    with sqlite3.connect(scoped_app["db"]) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE office_owned_resource_history SET action='updated' WHERE resource_id=?",
                (logic_id,),
            )


def test_scoped_office_child_resources_deny_cross_office_idor(scoped_app):
    org_admin = _login(scoped_app["app"], "org@example.test")
    manager = _login(scoped_app["app"], "manager@example.test")
    worker = _login(scoped_app["app"], "worker@example.test")
    office_a = _create_office(
        org_admin, scoped_app["org"], scoped_app["loc_a"],
        scoped_app["dept_a"], "child-office-a",
    )
    office_b = _create_office(
        org_admin, scoped_app["org"], scoped_app["loc_b"],
        scoped_app["dept_c"], "child-office-b",
    )
    created = org_admin.post(
        f"/api/v2/scoped/offices/{office_b}/resources/logic_binding",
        json={"resource_key": "private", "payload": {"secret": "not-exposed"}},
    )
    assert created.status_code == 201
    resource_id = created.get_json()["resource"]["resource_id"]
    assert manager.get(
        f"/api/v2/scoped/offices/{office_b}/resources/logic_binding/{resource_id}"
    ).status_code == 403
    assert worker.get(
        f"/api/v2/scoped/offices/{office_a}/resources/logic_binding"
    ).status_code == 200
    assert worker.get(
        f"/api/v2/scoped/offices/{office_b}/resources/logic_binding"
    ).status_code == 403
    assert manager.get(
        f"/api/v2/scoped/offices/{office_a}/resources/logic_binding/{resource_id}"
    ).status_code == 404


def test_super_admin_can_manage_child_resources_across_organizations(scoped_app):
    app = scoped_app["app"]
    platform = _platform_login(app)
    other_org = rbac.create_organization(
        scoped_app["db"], "Child Resource Foreign Org", "child-resource-foreign-org"
    )
    other_location = rbac.create_location(
        scoped_app["db"], other_org, "Foreign Branch", "child-resource-foreign-branch"
    )
    other_department = rbac.create_department(
        scoped_app["db"], other_org, other_location, "Foreign Team", "child-resource-foreign-team"
    )
    office_id = _create_office(
        platform, other_org, other_location, other_department, "superadmin-child-office"
    )
    created = platform.post(
        f"/api/v2/scoped/offices/{office_id}/resources/logic_binding",
        json={"resource_key": "platform-control", "payload": {"enabled": True}},
    )
    assert created.status_code == 201, created.get_json()
    resource_id = created.get_json()["resource"]["resource_id"]
    assert platform.get(
        f"/api/v2/scoped/offices/{office_id}/resources/logic_binding/{resource_id}"
    ).status_code == 200
    org_admin = _login(app, "org@example.test")
    assert org_admin.get(
        f"/api/v2/scoped/offices/{office_id}/resources/logic_binding/{resource_id}"
    ).status_code == 403
