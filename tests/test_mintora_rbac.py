"""Security tests for the foundational scoped RBAC schema."""
import json
import sqlite3

import pytest
from werkzeug.security import check_password_hash

import mintora_rbac as rbac


@pytest.fixture
def rbac_db(tmp_path):
    path = str(tmp_path / "rbac.sqlite3")
    rbac.init_rbac_db(path)
    return path


def test_schema_seeds_six_system_roles_and_enables_foreign_keys(rbac_db):
    with rbac.connect(rbac_db) as conn:
        roles = {row["role_key"]: row["scope_type"] for row in conn.execute(
            "SELECT role_key,scope_type FROM roles"
        )}
        assert roles == {
            "super_admin": "platform",
            "security_reviewer": "platform",
            "auditor": "platform",
            "organization_admin": "organization",
            "location_manager": "location",
            "client_worker": "department",
        }
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_hierarchical_foreign_keys_prevent_cross_organization_links(rbac_db):
    org_a = rbac.create_organization(rbac_db, "Organization A", "organization-a")
    org_b = rbac.create_organization(rbac_db, "Organization B", "organization-b")
    location_a = rbac.create_location(rbac_db, org_a, "Branch A", "branch-a")
    with pytest.raises(sqlite3.IntegrityError):
        rbac.create_department(rbac_db, org_b, location_a, "Invalid Department", "invalid")


def test_registration_is_pending_and_worker_role_is_department_scoped(rbac_db):
    org = rbac.create_organization(rbac_db, "Organization A", "organization-a")
    location = rbac.create_location(rbac_db, org, "Branch A", "branch-a")
    department = rbac.create_department(rbac_db, org, location, "Warehouse", "warehouse")
    user_id = rbac.create_pending_user(
        rbac_db, "worker@example.test", "Warehouse Worker", "Worker-Strong-Password-1",
        organization_id=org, location_id=location, department_id=department,
    )
    with rbac.connect(rbac_db) as conn:
        user = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        assert user["status"] == "pending"
        assert check_password_hash(user["password_hash"], "Worker-Strong-Password-1")
        assert user["password_hash"] != "Worker-Strong-Password-1"

    role_id = rbac.assign_role(
        rbac_db, user_id, "client_worker",
        organization_id=org, location_id=location, department_id=department,
    )
    assert role_id
    with rbac.connect(rbac_db) as conn:
        assignment = conn.execute(
            """SELECT r.role_key,ur.organization_id,ur.location_id,ur.department_id
               FROM user_roles ur JOIN roles r ON r.id=ur.role_id WHERE ur.user_id=?""",
            (user_id,),
        ).fetchone()
        assert tuple(assignment) == ("client_worker", org, location, department)


def test_role_scope_cannot_be_widened_or_mismatched(rbac_db):
    org = rbac.create_organization(rbac_db, "Organization A", "organization-a")
    location = rbac.create_location(rbac_db, org, "Branch A", "branch-a")
    department = rbac.create_department(rbac_db, org, location, "Warehouse", "warehouse")
    user_id = rbac.create_pending_user(
        rbac_db, "worker@example.test", "Worker", "Worker-Strong-Password-1",
        organization_id=org, location_id=location, department_id=department,
    )
    with pytest.raises(ValueError, match="exactly match"):
        rbac.assign_role(
            rbac_db, user_id, "client_worker",
            organization_id=org, location_id=location, department_id=None,
        )
    with pytest.raises(sqlite3.IntegrityError):
        with rbac.connect(rbac_db) as conn:
            location_role = conn.execute(
                "SELECT id FROM roles WHERE role_key='location_manager'"
            ).fetchone()["id"]
            conn.execute(
                """INSERT INTO user_roles(id,user_id,role_id,organization_id,location_id,department_id,created_at)
                   VALUES('bad-assignment',?,?,?,?,NULL,?)""",
                (user_id, location_role, org, location, rbac.utc_now()),
            )


def test_duplicate_role_assignment_is_rejected_for_null_and_tenant_scopes(rbac_db):
    platform_user = rbac.create_pending_user(
        rbac_db, "platform@example.test", "Platform User", "Platform-Strong-Password-1"
    )
    with rbac.connect(rbac_db) as conn:
        platform_role = conn.execute(
            "SELECT id FROM roles WHERE role_key='super_admin'"
        ).fetchone()["id"]
        conn.execute(
            """INSERT INTO user_roles(id,user_id,role_id,created_at)
               VALUES('platform-role-1',?,?,?)""",
            (platform_user, platform_role, rbac.utc_now()),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """INSERT INTO user_roles(id,user_id,role_id,created_at)
                   VALUES('platform-role-2',?,?,?)""",
                (platform_user, platform_role, rbac.utc_now()),
            )

    org = rbac.create_organization(rbac_db, "Organization A", "organization-a")
    org_user = rbac.create_pending_user(
        rbac_db, "org-admin@example.test", "Organization Admin",
        "Organization-Strong-Password-1", organization_id=org,
    )
    with rbac.connect(rbac_db) as conn:
        org_role = conn.execute(
            "SELECT id FROM roles WHERE role_key='organization_admin'"
        ).fetchone()["id"]
        conn.execute(
            """INSERT INTO user_roles(id,user_id,role_id,organization_id,created_at)
               VALUES('org-role-1',?,?,?,?)""",
            (org_user, org_role, org, rbac.utc_now()),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """INSERT INTO user_roles(id,user_id,role_id,organization_id,created_at)
                   VALUES('org-role-2',?,?,?,?)""",
                (org_user, org_role, org, rbac.utc_now()),
            )


def test_superadmin_seed_is_hashed_audited_and_one_time(rbac_db):
    user_id = rbac.seed_superadmin(
        rbac_db, "root@example.test", "Platform Owner", "SuperAdmin-Strong-Password-1"
    )
    with rbac.connect(rbac_db) as conn:
        user = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        assignment = conn.execute(
            """SELECT r.role_key FROM user_roles ur JOIN roles r ON r.id=ur.role_id
               WHERE ur.user_id=?""", (user_id,)
        ).fetchone()
        audit = conn.execute(
            "SELECT action,resource_type,resource_id FROM audit_logs WHERE actor_user_id=?",
            (user_id,),
        ).fetchone()
        assert user["status"] == "active"
        assert check_password_hash(user["password_hash"], "SuperAdmin-Strong-Password-1")
        assert assignment["role_key"] == "super_admin"
        assert tuple(audit) == ("super_admin_seeded", "user", user_id)
    with pytest.raises(ValueError, match="one-time"):
        rbac.seed_superadmin(
            rbac_db, "second@example.test", "Second Admin", "Another-Strong-Password-1"
        )


def test_audit_records_auth_events_and_is_append_only(rbac_db):
    event_id = rbac.record_audit(
        rbac_db, event_type="authentication", action="login_failed",
        resource_type="session", outcome="failure",
        details={"reason": "invalid_credentials"},
        ip_address="192.0.2.10", user_agent="test-agent",
    )
    with rbac.connect(rbac_db) as conn:
        event = conn.execute("SELECT * FROM audit_logs WHERE id=?", (event_id,)).fetchone()
        assert json.loads(event["details_json"]) == {"reason": "invalid_credentials"}
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE audit_logs SET action='tampered' WHERE id=?", (event_id,))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM audit_logs WHERE id=?", (event_id,))


def test_invalid_password_and_audit_payload_are_rejected(rbac_db):
    with pytest.raises(ValueError):
        rbac.create_pending_user(
            rbac_db, "bad@example.test", "Bad User", "short",
        )
    with pytest.raises(ValueError, match="16 KiB"):
        rbac.record_audit(
            rbac_db, event_type="test", action="oversized", resource_type="test",
            details={"data": "x" * 17000},
        )
