"""Acceptance Test Baseline v1.0: isolated, synthetic, API-level RBAC checks.

This suite creates fresh SQLite databases under pytest's temporary directory.
It never imports the production app runtime or opens legacy tenant databases.
"""
import json
import sqlite3

import pytest
from flask import Flask

import mintora_auth_v2 as auth
import mintora_rbac as rbac
from platform_admin_store import bootstrap_platform_admin, init_platform_admin_db


PASSWORD = "Acceptance-Only-Strong-Password-2026!"
ADMIN_EMAIL = "platform-admin@acceptance.test"
ORG_ADMIN_EMAIL = "org-admin@acceptance.test"
MANAGER_EMAIL = "location-manager@acceptance.test"
WORKER_EMAIL = "worker-d1@acceptance.test"
CLIENT_EMAIL = "client-d2@acceptance.test"


@pytest.fixture
def acceptance_env(tmp_path):
    """Build a disposable org/branch/department hierarchy and active test users."""
    admin_db = str(tmp_path / "platform-admin.sqlite3")
    rbac_db = str(tmp_path / "rbac-acceptance.sqlite3")
    init_platform_admin_db(admin_db)
    bootstrap_platform_admin(admin_db, ADMIN_EMAIL, PASSWORD)

    app = Flask("mintora_rbac_acceptance")
    app.config.update(
        TESTING=True,
        SECRET_KEY="acceptance-suite-only-secret-key",
        MINTORA_PUBLIC_BASE_URL="https://acceptance.invalid",
    )
    auth.register_auth_v2(app, rbac_db, admin_db)

    client = app.test_client()
    for email in (ORG_ADMIN_EMAIL, MANAGER_EMAIL, WORKER_EMAIL, CLIENT_EMAIL):
        response = client.post(
            "/api/v2/auth/register",
            json={
                "email": email,
                "display_name": email.split("@")[0],
                "password": PASSWORD,
                "place_name": "Acceptance Organization A",
            },
        )
        assert response.status_code == 202, response.get_json()

    with app.app_context():
        org_a = auth._resolve_or_create_org("Acceptance Organization A")

    org_b = rbac.create_organization(rbac_db, "Acceptance Organization B", "acceptance-org-b")
    branch_a1 = rbac.create_location(rbac_db, org_a, "Branch A1", "acceptance-a1")
    branch_a2 = rbac.create_location(rbac_db, org_a, "Branch A2", "acceptance-a2")
    branch_b1 = rbac.create_location(rbac_db, org_b, "Branch B1", "acceptance-b1")
    dept_a1 = rbac.create_department(rbac_db, org_a, branch_a1, "Department A1", "acceptance-d-a1")
    dept_a2 = rbac.create_department(rbac_db, org_a, branch_a1, "Department A2", "acceptance-d-a2")
    dept_a3 = rbac.create_department(rbac_db, org_a, branch_a2, "Department A3", "acceptance-d-a3")
    dept_b1 = rbac.create_department(rbac_db, org_b, branch_b1, "Department B1", "acceptance-d-b1")

    with sqlite3.connect(admin_db) as conn:
        platform_admin_id = conn.execute(
            "SELECT id FROM platform_admins WHERE username=?", (ADMIN_EMAIL,)
        ).fetchone()[0]
    with sqlite3.connect(rbac_db) as conn:
        user_ids = {
            email: conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()[0]
            for email in (ORG_ADMIN_EMAIL, MANAGER_EMAIL, WORKER_EMAIL, CLIENT_EMAIL)
        }

    assignments = (
        (ORG_ADMIN_EMAIL, "organization_admin", org_a, None, None),
        (MANAGER_EMAIL, "location_manager", org_a, branch_a1, None),
        (WORKER_EMAIL, "client_worker", org_a, branch_a1, dept_a1),
        (CLIENT_EMAIL, "client_worker", org_a, branch_a1, dept_a2),
    )
    with app.app_context():
        for email, role, organization_id, location_id, department_id in assignments:
            auth.approve_pending_user(
                user_ids[email],
                role_key=role,
                organization_id=organization_id,
                location_id=location_id,
                department_id=department_id,
                actor_admin_id=platform_admin_id,
            )

    return {
        "app": app,
        "db": rbac_db,
        "admin_db": admin_db,
        "org_a": org_a,
        "org_b": org_b,
        "branch_a1": branch_a1,
        "branch_a2": branch_a2,
        "branch_b1": branch_b1,
        "dept_a1": dept_a1,
        "dept_a2": dept_a2,
        "dept_a3": dept_a3,
        "dept_b1": dept_b1,
        "users": user_ids,
        "tmp_path": tmp_path,
    }


def login(env, email):
    client = env["app"].test_client()
    credentials = {"email": email, "password": PASSWORD}
    if email != ADMIN_EMAIL:
        credentials["place_name"] = "Acceptance Organization A"
    response = client.post("/api/v2/auth/login", json=credentials)
    assert response.status_code == 200, response.get_json()
    return client


def create_record(client, env, org, branch, department, title):
    response = client.post(
        "/api/v2/scoped/records",
        json={
            "organization_id": org,
            "location_id": branch,
            "department_id": department,
            "payload": {"title": title},
        },
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["record_id"]


def create_office(client, env, org, branch, department, slug):
    response = client.post(
        "/api/v2/scoped/offices",
        json={
            "title": f"Acceptance {slug}",
            "slug": slug,
            "specialty": "Acceptance QA",
            "organization_id": org,
            "location_id": branch,
            "department_id": department,
        },
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["office_id"]


def audit_count(env, action, outcome="denied", resource_id=None):
    sql = "SELECT COUNT(*) FROM audit_logs WHERE action=? AND outcome=?"
    args = [action, outcome]
    if resource_id is not None:
        sql += " AND resource_id=?"
        args.append(resource_id)
    with sqlite3.connect(env["db"]) as conn:
        return conn.execute(sql, args).fetchone()[0]


def test_role_matrix_and_resource_scope_are_enforced_through_api(acceptance_env):
    env = acceptance_env
    platform = login(env, ADMIN_EMAIL)
    org_admin = login(env, ORG_ADMIN_EMAIL)
    manager = login(env, MANAGER_EMAIL)
    worker = login(env, WORKER_EMAIL)
    client = login(env, CLIENT_EMAIL)

    assert platform.get("/api/v2/admin/users").status_code == 200
    assert platform.get("/api/v2/auth/session").get_json()["role"] == "super_admin"
    with sqlite3.connect(env["admin_db"]) as admin_conn:
        platform_id = admin_conn.execute(
            "SELECT id FROM platform_admins WHERE username=?", (ADMIN_EMAIL,)
        ).fetchone()[0]
    with sqlite3.connect(env["db"]) as rbac_conn:
        mirrored_id = rbac_conn.execute(
            "SELECT id FROM users WHERE email=?", (ADMIN_EMAIL,)
        ).fetchone()[0]
    assert mirrored_id == platform_id
    for principal in (org_admin, manager, worker, client):
        assert principal.get("/api/v2/admin/users").status_code == 403

    # Platform Admin is the same Super Admin principal and can cross orgs.
    cross_org_id = create_record(
        platform, env, env["org_b"], env["branch_b1"], env["dept_b1"], "platform-cross-org"
    )
    assert platform.get(f"/api/v2/scoped/records/{cross_org_id}").status_code == 200
    assert org_admin.get(f"/api/v2/scoped/records/{cross_org_id}").status_code == 403

    # Organization Admin is bounded by organization.
    org_record = create_record(
        org_admin, env, env["org_a"], env["branch_a1"], env["dept_a1"], "org-record"
    )
    assert org_admin.get(f"/api/v2/scoped/records/{org_record}").status_code == 200
    assert org_admin.patch(
        f"/api/v2/scoped/records/{org_record}",
        json={"payload": {"title": "org-admin-updated"}},
    ).status_code == 200
    assert org_admin.delete(f"/api/v2/scoped/records/{org_record}").status_code == 200
    assert org_admin.post(
        "/api/v2/scoped/records",
        json={
            "organization_id": env["org_b"],
            "location_id": env["branch_b1"],
            "department_id": env["dept_b1"],
            "payload": {"title": "forged-org"},
        },
    ).status_code == 403

    # Location Manager inherits access across departments in its branch, not another branch.
    branch_record = create_record(
        org_admin, env, env["org_a"], env["branch_a1"], env["dept_a2"], "same-branch"
    )
    other_branch_record = create_record(
        org_admin, env, env["org_a"], env["branch_a2"], env["dept_a3"], "other-branch"
    )
    assert manager.get(f"/api/v2/scoped/records/{branch_record}").status_code == 200
    assert manager.get(f"/api/v2/scoped/records/{other_branch_record}").status_code == 403
    manager_owned = create_record(
        manager, env, env["org_a"], env["branch_a1"], env["dept_a2"], "manager-owned"
    )
    assert manager.patch(
        f"/api/v2/scoped/records/{manager_owned}",
        json={"payload": {"title": "manager-updated"}},
    ).status_code == 200
    assert manager.delete(f"/api/v2/scoped/records/{manager_owned}").status_code == 200

    # Worker and Client share the department-scoped client_worker role, but
    # their persisted department memberships are distinct.
    worker_record = create_record(
        worker, env, env["org_a"], env["branch_a1"], env["dept_a1"], "worker-own"
    )
    assert worker.get(f"/api/v2/scoped/records/{worker_record}").status_code == 200
    assert client.get(f"/api/v2/scoped/records/{worker_record}").status_code == 403
    assert client.get(f"/api/v2/scoped/records/{branch_record}").status_code == 200
    assert worker.patch(
        f"/api/v2/scoped/records/{worker_record}",
        json={"payload": {"title": "worker-updated"}},
    ).status_code == 200
    assert worker.delete(f"/api/v2/scoped/records/{worker_record}").status_code == 200
    client_owned = create_record(
        client, env, env["org_a"], env["branch_a1"], env["dept_a2"], "client-owned"
    )
    assert client.patch(
        f"/api/v2/scoped/records/{client_owned}",
        json={"payload": {"title": "client-updated"}},
    ).status_code == 200
    assert client.delete(f"/api/v2/scoped/records/{client_owned}").status_code == 200

    # A worker cannot mutate another actor's record even inside the same department.
    manager_same_dept_record = create_record(
        org_admin, env, env["org_a"], env["branch_a1"], env["dept_a1"], "not-worker-owned"
    )
    assert worker.patch(
        f"/api/v2/scoped/records/{manager_same_dept_record}",
        json={"payload": {"title": "ownership-takeover"}},
    ).status_code == 403
    assert worker.delete(f"/api/v2/scoped/records/{manager_same_dept_record}").status_code == 403

    assert audit_count(env, "scoped_record_create_denied") >= 1
    assert audit_count(env, "scoped_record_read_denied", resource_id=other_branch_record) >= 1
    assert audit_count(env, "scoped_record_update_denied", resource_id=manager_same_dept_record) >= 1
    assert audit_count(env, "scoped_record_delete_denied", resource_id=manager_same_dept_record) >= 1


def test_office_child_resources_inherit_parent_scope_and_reject_idor(acceptance_env):
    env = acceptance_env
    platform = login(env, ADMIN_EMAIL)
    org_admin = login(env, ORG_ADMIN_EMAIL)
    manager = login(env, MANAGER_EMAIL)
    worker = login(env, WORKER_EMAIL)
    client = login(env, CLIENT_EMAIL)

    office_a1 = create_office(
        org_admin, env, env["org_a"], env["branch_a1"], env["dept_a1"], "owned-a1"
    )
    office_a2 = create_office(
        org_admin, env, env["org_a"], env["branch_a1"], env["dept_a2"], "owned-a2"
    )
    office_other_branch = create_office(
        org_admin, env, env["org_a"], env["branch_a2"], env["dept_a3"], "owned-a3"
    )
    office_other_org = create_office(
        platform, env, env["org_b"], env["branch_b1"], env["dept_b1"], "owned-b1"
    )

    # Parent access: org admin sees all within org; manager sees branch; worker sees department.
    assert org_admin.get(f"/api/v2/scoped/offices/{office_a2}").status_code == 200
    assert manager.get(f"/api/v2/scoped/offices/{office_a2}").status_code == 200
    assert manager.get(f"/api/v2/scoped/offices/{office_other_branch}").status_code == 403
    assert worker.get(f"/api/v2/scoped/offices/{office_a1}").status_code == 200
    assert worker.get(f"/api/v2/scoped/offices/{office_a2}").status_code == 403
    assert client.get(f"/api/v2/scoped/offices/{office_a1}").status_code == 403
    assert org_admin.get(f"/api/v2/scoped/offices/{office_other_org}").status_code == 403

    # Child resources inherit their office's stored lineage; caller-supplied
    # owner IDs cannot transfer or widen that ownership.
    created = manager.post(
        f"/api/v2/scoped/offices/{office_a1}/resources/logic_binding",
        json={"resource_key": "routing", "payload": {"mode": "department"}},
    )
    assert created.status_code == 201, created.get_json()
    resource_id = created.get_json()["resource"]["resource_id"]
    resource = created.get_json()["resource"]
    assert resource["office_id"] == office_a1

    assert worker.get(
        f"/api/v2/scoped/offices/{office_a1}/resources/logic_binding"
    ).status_code == 200
    assert client.get(
        f"/api/v2/scoped/offices/{office_a1}/resources/logic_binding"
    ).status_code == 403
    assert manager.get(
        f"/api/v2/scoped/offices/{office_other_branch}/resources/logic_binding"
    ).status_code == 403
    assert manager.get(
        f"/api/v2/scoped/offices/{office_other_branch}/resources/logic_binding/{resource_id}"
    ).status_code == 404
    assert worker.patch(
        f"/api/v2/scoped/offices/{office_a1}/resources/logic_binding/{resource_id}",
        json={"payload": {"forged": True}},
    ).status_code == 403
    assert manager.patch(
        f"/api/v2/scoped/offices/{office_a1}/resources/logic_binding/{resource_id}",
        json={"office_id": office_other_branch, "payload": {"forged": True}},
    ).status_code == 403
    assert platform.get(
        f"/api/v2/scoped/offices/{office_other_org}/resources/logic_binding"
    ).status_code == 200

    assert audit_count(env, "office_resource_list_denied") >= 1
    assert audit_count(env, "office_resource_mutation_denied") >= 1
    assert audit_count(env, "office_resource_immutable_fields_denied") >= 1



def test_all_four_office_child_resource_types_enforce_inherited_scope_and_audit(acceptance_env):
    env = acceptance_env
    platform = login(env, ADMIN_EMAIL)
    org_admin = login(env, ORG_ADMIN_EMAIL)
    manager = login(env, MANAGER_EMAIL)
    worker = login(env, WORKER_EMAIL)
    client = login(env, CLIENT_EMAIL)

    office_a1 = create_office(
        org_admin, env, env["org_a"], env["branch_a1"], env["dept_a1"], "matrix-a1"
    )
    office_other_department = create_office(
        org_admin, env, env["org_a"], env["branch_a1"], env["dept_a2"], "matrix-a2"
    )
    office_other_branch = create_office(
        org_admin, env, env["org_a"], env["branch_a2"], env["dept_a3"], "matrix-a3"
    )
    office_other_org = create_office(
        platform, env, env["org_b"], env["branch_b1"], env["dept_b1"], "matrix-b1"
    )

    # Every supported child type derives its owner exclusively from office_scope.
    for resource_type in ("logic_binding", "factory_draft", "agent_role", "reference_usage"):
        key = "analyst" if resource_type == "agent_role" else f"acceptance-{resource_type}"
        created = manager.post(
            f"/api/v2/scoped/offices/{office_a1}/resources/{resource_type}",
            json={"resource_key": key, "payload": {"marker": resource_type}},
        )
        assert created.status_code == 201, (resource_type, created.get_json())
        resource_id = created.get_json()["resource"]["resource_id"]
        assert created.get_json()["resource"]["office_id"] == office_a1

        # Same department is readable; another department is not.
        assert worker.get(
            f"/api/v2/scoped/offices/{office_a1}/resources/{resource_type}/{resource_id}"
        ).status_code == 200
        assert client.get(
            f"/api/v2/scoped/offices/{office_a1}/resources/{resource_type}/{resource_id}"
        ).status_code == 403
        assert worker.get(
            f"/api/v2/scoped/offices/{office_other_department}/resources/{resource_type}"
        ).status_code == 403

        # Location Manager inherits within the branch, not across branches.
        branch_key = "executor" if resource_type == "agent_role" else f"branch-{resource_type}"
        branch_foreign = org_admin.post(
            f"/api/v2/scoped/offices/{office_other_branch}/resources/{resource_type}",
            json={
                "resource_key": branch_key,
                "payload": {"marker": "branch-private"},
            },
        )
        assert branch_foreign.status_code == 201
        branch_resource_id = branch_foreign.get_json()["resource"]["resource_id"]
        assert manager.get(
            f"/api/v2/scoped/offices/{office_other_branch}/resources/{resource_type}/{branch_resource_id}"
        ).status_code == 403

        # Organization Admin cannot cross organizations; Platform Admin can.
        org_key = "reporter" if resource_type == "agent_role" else f"org-{resource_type}"
        org_foreign = platform.post(
            f"/api/v2/scoped/offices/{office_other_org}/resources/{resource_type}",
            json={
                "resource_key": org_key,
                "payload": {"marker": "org-private"},
            },
        )
        assert org_foreign.status_code == 201
        org_resource_id = org_foreign.get_json()["resource"]["resource_id"]
        assert org_admin.get(
            f"/api/v2/scoped/offices/{office_other_org}/resources/{resource_type}/{org_resource_id}"
        ).status_code == 403
        assert platform.get(
            f"/api/v2/scoped/offices/{office_other_org}/resources/{resource_type}/{org_resource_id}"
        ).status_code == 200

        # Client/Worker is read-only for child resources, even in its own office.
        assert worker.patch(
            f"/api/v2/scoped/offices/{office_a1}/resources/{resource_type}/{resource_id}",
            json={"payload": {"marker": "worker-tamper"}},
        ).status_code == 403
        assert worker.delete(
            f"/api/v2/scoped/offices/{office_a1}/resources/{resource_type}/{resource_id}"
        ).status_code == 403

        if resource_type != "factory_draft":
            updated = manager.patch(
                f"/api/v2/scoped/offices/{office_a1}/resources/{resource_type}/{resource_id}",
                json={"payload": {"marker": "manager-updated"}},
            )
            assert updated.status_code == 200, (resource_type, updated.get_json())
            history = manager.get(
                f"/api/v2/scoped/offices/{office_a1}/resources/{resource_type}/{resource_id}/history"
            )
            assert history.status_code == 200
            assert [entry["action"] for entry in history.get_json()["history"]] == [
                "created", "updated"
            ]
            assert manager.delete(
                f"/api/v2/scoped/offices/{office_a1}/resources/{resource_type}/{resource_id}"
            ).status_code == 200

    with rbac.connect(env["db"]) as conn:
        denied_details = [
            json.loads(row["details_json"])
            for row in conn.execute("SELECT details_json FROM audit_logs WHERE outcome='denied'")
        ]
        for resource_type in ("logic_binding", "factory_draft", "agent_role", "reference_usage"):
            assert any(item.get("resource_type") == resource_type for item in denied_details), resource_type
        history_row = conn.execute(
            """SELECT history_id FROM office_owned_resource_history
               WHERE resource_type='logic_binding' ORDER BY created_at DESC LIMIT 1"""
        ).fetchone()
        assert history_row is not None
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "UPDATE office_owned_resource_history SET action='tampered' WHERE history_id=?",
                (history_row["history_id"],),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "DELETE FROM office_owned_resource_history WHERE history_id=?",
                (history_row["history_id"],),
            )


def test_factory_draft_approval_is_role_separated_and_final_state_is_immutable(acceptance_env):
    env = acceptance_env
    org_admin = login(env, ORG_ADMIN_EMAIL)
    manager = login(env, MANAGER_EMAIL)
    office_id = create_office(
        org_admin, env, env["org_a"], env["branch_a1"], env["dept_a1"], "approval-office"
    )
    created = manager.post(
        f"/api/v2/scoped/offices/{office_id}/resources/factory_draft",
        json={"resource_key": "approval-flow", "payload": {"version": 1}},
    )
    assert created.status_code == 201
    resource_id = created.get_json()["resource"]["resource_id"]
    base = f"/api/v2/scoped/offices/{office_id}/resources/factory_draft/{resource_id}"

    submitted = manager.patch(base, json={"status": "submitted"})
    assert submitted.status_code == 200
    assert manager.patch(base, json={"status": "approved"}).status_code == 403
    approved = org_admin.patch(base, json={"status": "approved"})
    assert approved.status_code == 200
    assert approved.get_json()["resource"]["status"] == "approved"
    assert manager.patch(base, json={"payload": {"version": 2}}).status_code == 409
    assert manager.delete(base).status_code == 409

    history = org_admin.get(base + "/history")
    assert history.status_code == 200
    assert [item["action"] for item in history.get_json()["history"]] == [
        "created", "submitted", "approved"
    ]
    assert audit_count(env, "office_draft_approval_denied") >= 1
    assert audit_count(env, "office_draft_approved", outcome="success") >= 1


def test_disabled_office_blocks_every_child_resource_operation(acceptance_env):
    env = acceptance_env
    org_admin = login(env, ORG_ADMIN_EMAIL)
    manager = login(env, MANAGER_EMAIL)
    office_id = create_office(
        org_admin, env, env["org_a"], env["branch_a1"], env["dept_a1"], "disabled-parent"
    )
    created = manager.post(
        f"/api/v2/scoped/offices/{office_id}/resources/logic_binding",
        json={"resource_key": "before-disable", "payload": {"active": True}},
    )
    assert created.status_code == 201
    resource_id = created.get_json()["resource"]["resource_id"]
    assert org_admin.delete(f"/api/v2/scoped/offices/{office_id}").status_code == 200
    assert manager.get(
        f"/api/v2/scoped/offices/{office_id}/resources/logic_binding"
    ).status_code == 409
    assert manager.get(
        f"/api/v2/scoped/offices/{office_id}/resources/logic_binding/{resource_id}"
    ).status_code == 409
    assert manager.post(
        f"/api/v2/scoped/offices/{office_id}/resources/logic_binding",
        json={"resource_key": "after-disable", "payload": {"active": False}},
    ).status_code == 409
    assert audit_count(env, "office_resource_access_denied") >= 3


def test_orphan_child_resource_is_blocked_by_database_fk_and_api(acceptance_env):
    env = acceptance_env
    org_admin = login(env, ORG_ADMIN_EMAIL)
    office_id = create_office(
        org_admin, env, env["org_a"], env["branch_a1"], env["dept_a1"], "orphan-parent"
    )

    # The API cannot address a non-existent parent office.
    missing = org_admin.post(
        "/api/v2/scoped/offices/nonexistent-office/resources/logic_binding",
        json={"resource_key": "orphan", "payload": {"must_not_exist": True}},
    )
    assert missing.status_code == 404

    # Even a direct write against the isolated test DB cannot create an orphan.
    with rbac.connect(env["db"]) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """INSERT INTO office_owned_resources
                   (resource_id,office_id,resource_type,resource_key,status,payload_json,
                    created_by,updated_by,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    "orphan-acceptance-resource",
                    "missing-office-parent",
                    "logic_binding",
                    "orphan",
                    "active",
                    "{}",
                    env["users"][ORG_ADMIN_EMAIL],
                    env["users"][ORG_ADMIN_EMAIL],
                    "2026-12-27T00:00:00+00:00",
                    "2026-12-27T00:00:00+00:00",
                ),
            )

    # The valid parent remains intact after the rejected orphan attempt.
    assert org_admin.get(f"/api/v2/scoped/offices/{office_id}").status_code == 200


def test_scope_claim_tampering_and_unauthenticated_access_fail_closed(acceptance_env):
    env = acceptance_env
    org_admin = login(env, ORG_ADMIN_EMAIL)
    manager = login(env, MANAGER_EMAIL)
    anonymous = env["app"].test_client()

    target = create_record(
        org_admin, env, env["org_a"], env["branch_a2"], env["dept_a3"], "protected-target"
    )
    forged = manager.patch(
        f"/api/v2/scoped/records/{target}",
        json={
            "organization_id": env["org_a"],
            "location_id": env["branch_a1"],
            "department_id": env["dept_a1"],
            "payload": {"title": "forged-scope"},
        },
    )
    assert forged.status_code == 403
    assert anonymous.get(f"/api/v2/scoped/records/{target}").status_code == 401
    assert anonymous.get("/api/v2/admin/users").status_code == 401
    assert audit_count(env, "scoped_record_update_denied", resource_id=target) >= 1


def test_audit_log_is_append_only_and_denials_are_recorded(acceptance_env):
    env = acceptance_env
    org_admin = login(env, ORG_ADMIN_EMAIL)
    manager = login(env, MANAGER_EMAIL)
    target = create_record(
        org_admin, env, env["org_a"], env["branch_a2"], env["dept_a3"], "audit-target"
    )

    denied = manager.get(f"/api/v2/scoped/records/{target}")
    assert denied.status_code == 403
    assert audit_count(env, "scoped_record_read_denied", resource_id=target) >= 1

    with rbac.connect(env["db"]) as conn:
        event = conn.execute(
            """SELECT id,action,outcome,resource_id FROM audit_logs
               WHERE action='scoped_record_read_denied' AND resource_id=?
               ORDER BY created_at DESC LIMIT 1""",
            (target,),
        ).fetchone()
        assert event is not None
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE audit_logs SET action='tampered' WHERE id=?", (event["id"],))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM audit_logs WHERE id=?", (event["id"],))
