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
