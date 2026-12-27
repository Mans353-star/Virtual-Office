"""Tests for isolated, read-only legacy office inventory and proof gates."""
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from mintora_rbac import init_rbac_db
from mintora_tenants import init_registry, provision_tenant
from tools.legacy_office_inventory import InventoryError, _file_digest, _readonly_connect, inventory


@pytest.fixture
def isolated_snapshot(tmp_path):
    root = tmp_path / "isolated"
    root.mkdir()
    data_dir = root / "tenants"
    registry = root / "registry.sqlite3"
    rbac_db = root / "rbac.sqlite3"
    init_registry(str(registry), str(data_dir))
    tenant = provision_tenant(
        str(registry), str(data_dir), "Inventory Test Tenant",
        "owner@example.test", "Inventory-Strong-Password-2026!",
    )
    source_db = Path(tenant["db_path"])
    with sqlite3.connect(source_db) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(
            """
            CREATE TABLE offices (
                id INTEGER PRIMARY KEY,
                slug TEXT NOT NULL,
                specialty TEXT NOT NULL,
                created_at TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE office_logic_bindings (
                office_id INTEGER PRIMARY KEY REFERENCES offices(id),
                profile_office_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                approved_by TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE office_logic_binding_history (
                id INTEGER PRIMARY KEY,
                office_id INTEGER NOT NULL REFERENCES offices(id),
                profile_office_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                approved_by TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(office_id, version)
            );
            CREATE TABLE office_factory_drafts (
                id INTEGER PRIMARY KEY,
                office_id TEXT NOT NULL,
                office_title TEXT NOT NULL,
                blueprint_json TEXT NOT NULL,
                blueprint_sha256 TEXT NOT NULL,
                status TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at TEXT NOT NULL,
                approved_by TEXT,
                approved_at TEXT,
                approved_office_id INTEGER REFERENCES offices(id)
            );
            CREATE TABLE agents (
                id INTEGER PRIMARY KEY,
                office_id INTEGER NOT NULL REFERENCES offices(id),
                role TEXT NOT NULL,
                name TEXT NOT NULL,
                last_model TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE office_reference_usage (
                id INTEGER PRIMARY KEY,
                office_id INTEGER NOT NULL REFERENCES offices(id),
                task_id INTEGER NOT NULL,
                reference_key TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            INSERT INTO offices(id,slug,specialty,created_at,is_active)
                VALUES(1,'legacy-office','Testing','2026-12-27T00:00:00+00:00',1);
            INSERT INTO office_logic_bindings
                VALUES(1,'profile-a',1,'legacy-approver','2026-12-27T00:00:00+00:00');
            INSERT INTO office_logic_binding_history
                VALUES(1,1,'profile-a',1,'legacy-approver','2026-12-27T00:00:00+00:00');
            INSERT INTO office_factory_drafts
                VALUES(1,'1','Legacy office','{"secret":"must-not-leak"}',
                       'e2e2210878283a774a9b87ad0d8a4bbf0efefa10c0f9afb4bb382c8af2a5cb0c',
                       'draft','legacy-creator','2026-12-27T00:00:00+00:00',
                       NULL,NULL,1);
            INSERT INTO agents
                VALUES(1,1,'analyst','Private agent name','private-model','2026-12-27T00:00:00+00:00');
            INSERT INTO office_reference_usage
                VALUES(1,1,99,'private-reference','2026-12-27T00:00:00+00:00');
            """
        )
    init_rbac_db(str(rbac_db))
    with sqlite3.connect(rbac_db) as conn:
        conn.execute(
            """CREATE TABLE office_scope (
                office_id TEXT PRIMARY KEY, title TEXT NOT NULL, slug TEXT NOT NULL,
                specialty TEXT NOT NULL, status TEXT NOT NULL, organization_id TEXT NOT NULL,
                location_id TEXT NOT NULL, department_id TEXT NOT NULL, created_by TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )"""
        )
        conn.execute(
            "INSERT INTO organizations(id,name,slug,status,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            ("org-1", "Inventory Org", "inventory-org", "active", "now", "now"),
        )
        conn.execute(
            """INSERT INTO locations(id,organization_id,name,slug,status,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)""",
            ("loc-1", "org-1", "Inventory Branch", "inventory-branch", "active", "now", "now"),
        )
        conn.execute(
            """INSERT INTO departments(id,organization_id,location_id,name,slug,status,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            ("dep-1", "org-1", "loc-1", "Inventory Dept", "inventory-dept", "active", "now", "now"),
        )
        conn.execute(
            "INSERT INTO users(id,email,display_name,status,password_hash,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            ("super-admin-user", "root@example.test", "Root", "active", "not-used", "now", "now"),
        )
        role_id = conn.execute(
            "SELECT id FROM roles WHERE role_key='super_admin'"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO user_roles(id,user_id,role_id,created_at) VALUES(?,?,?,?)",
            ("super-role-link", "super-admin-user", role_id, "now"),
        )
        conn.execute(
            """INSERT INTO office_scope
               (office_id,title,slug,specialty,status,organization_id,location_id,
                department_id,created_by,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            ("rbac-office-1", "Target Office", "target-office", "Testing", "active",
             "org-1", "loc-1", "dep-1", "super-admin-user", "now", "now"),
        )
    # Keep fixtures checkpointed: production inventory must reject non-empty WALs.
    for database in (registry, rbac_db, source_db):
        with sqlite3.connect(database) as checkpoint_conn:
            result = checkpoint_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if result and result[0] != 0:
                raise RuntimeError("Could not checkpoint isolated fixture database")
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{database}{suffix}")
            if sidecar.exists():
                sidecar.unlink()

    return {
        "root": root, "registry": registry, "data_dir": data_dir,
        "rbac": rbac_db, "tenant_id": tenant["tenant_id"], "source": source_db,
    }


def _run(snapshot, mapping=None):
    return inventory(
        snapshot["registry"], snapshot["data_dir"], snapshot["rbac"],
        snapshot["root"], mapping,
    )


def test_inventory_discovers_real_schemas_and_never_writes_without_evidence(isolated_snapshot):
    snapshot = isolated_snapshot
    before = {
        path: _file_digest(path)
        for path in (snapshot["registry"], snapshot["rbac"], snapshot["source"])
    }
    report = _run(snapshot)
    after = {
        path: _file_digest(path)
        for path in (snapshot["registry"], snapshot["rbac"], snapshot["source"])
    }

    assert before == after
    assert report["writes_performed"] == 0
    assert report["legacy_routes_opened"] == 0
    assert report["migration_performed"] is False
    assert report["tenants"]["safely_resolved"] == 1
    assert report["tables"]["office_reference_usage"]["rows"] == 1
    assert report["tables"]["office_reference_usage"]["schemas"][0]["columns"]
    assert report["resources"]["office"]["total"] == 1
    assert report["resources"]["office"]["ownership_proven"] == 0
    assert report["resources"]["office"]["blocked"] == 1
    assert report["resources"]["logic_binding"]["total"] == 1
    assert report["resources"]["factory_draft"]["total"] == 1
    assert report["resources"]["agent_role"]["total"] == 1
    assert report["resources"]["reference_usage"]["total"] == 1
    assert all(item["ownership_proven"] is False for item in report["records"])
    serialized = json.dumps(report, ensure_ascii=False)
    assert "must-not-leak" not in serialized
    assert "Private agent name" not in serialized
    assert "private-model" not in serialized
    assert "private-reference" not in serialized


def test_inventory_accepts_only_complete_matching_ownership_evidence(isolated_snapshot):
    snapshot = isolated_snapshot
    initial = _run(snapshot)
    evidence_path = snapshot["root"] / "mapping.json"
    evidence = [{
        "legacy_tenant_id": snapshot["tenant_id"],
        "legacy_office_id": "1",
        "target_office_id": "rbac-office-1",
        "evidence_ref": "SECURITY-REVIEW-2026-001",
        "approved_by": "super-admin-user",
        "mapping_version": "1",
        "source_snapshot_sha256": initial["source_snapshot_digests"][snapshot["tenant_id"]],
        "target_snapshot_sha256": initial["target_snapshot_sha256"],
    }]
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
    before = [_file_digest(snapshot[key]) for key in ("registry", "rbac", "source")]
    report = _run(snapshot, evidence_path)
    after = [_file_digest(snapshot[key]) for key in ("registry", "rbac", "source")]

    assert before == after
    assert report["resources"]["office"]["ownership_proven"] == 1
    assert report["resources"]["logic_binding"]["ownership_proven"] == 1
    assert report["resources"]["logic_binding_history"]["ownership_proven"] == 1
    assert report["resources"]["factory_draft"]["ownership_proven"] == 1
    assert report["resources"]["agent_role"]["ownership_proven"] == 1
    assert report["resources"]["reference_usage"]["ownership_proven"] == 1
    assert all(record["ownership_proven"] for record in report["records"])
    assert report["writes_performed"] == 0
    assert report["legacy_routes_opened"] == 0


def test_inventory_blocks_snapshot_mismatch_and_orphan_children(isolated_snapshot):
    snapshot = isolated_snapshot
    initial = _run(snapshot)
    with sqlite3.connect(snapshot["source"]) as conn:
        conn.execute(
            "INSERT INTO agents(id,office_id,role,name,created_at) VALUES(2,999,'analyst','hidden','now')"
        )
    changed = _run(snapshot)
    evidence_path = snapshot["root"] / "mapping-conflict.json"
    evidence = [{
        "legacy_tenant_id": snapshot["tenant_id"],
        "legacy_office_id": "1",
        "target_office_id": "rbac-office-1",
        "evidence_ref": "SECURITY-REVIEW-2026-002",
        "approved_by": "super-admin-user",
        "mapping_version": "1",
        "source_snapshot_sha256": initial["source_snapshot_digests"][snapshot["tenant_id"]],
        "target_snapshot_sha256": changed["target_snapshot_sha256"],
    }]
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
    report = _run(snapshot, evidence_path)

    assert report["resources"]["office"]["ownership_proven"] == 0
    assert report["resources"]["office"]["conflicted"] == 1
    assert report["resources"]["agent_role"]["orphaned"] == 1
    assert report["resources"]["agent_role"]["blocked"] >= 1
    assert any("SOURCE_SNAPSHOT_EVIDENCE_MISMATCH" in item["blockers"]
               for item in report["offices"])
    assert any("CHILD_REFERENCES_MISSING_OFFICE" in item["blockers"]
               for item in report["records"] if item["table"] == "agents")
    assert report["writes_performed"] == 0
    assert report["legacy_routes_opened"] == 0


def test_inventory_rejects_paths_outside_isolated_root(isolated_snapshot, tmp_path):
    outside = tmp_path / "outside.sqlite3"
    sqlite3.connect(outside).close()
    with pytest.raises(InventoryError):
        inventory(
            outside, isolated_snapshot["data_dir"], isolated_snapshot["rbac"],
            isolated_snapshot["root"],
        )


def test_readonly_sqlite_connection_rejects_mutations(isolated_snapshot):
    with _readonly_connect(isolated_snapshot["source"]) as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO offices(id,slug,specialty,created_at) VALUES(2,'blocked','blocked','now')")



def test_schema_only_inventory_is_read_only_and_reports_actual_structure(isolated_snapshot):
    from tools.legacy_office_inventory import schema_inventory

    snapshot = isolated_snapshot
    before = _file_digest(snapshot["rbac"])
    report = schema_inventory(snapshot["rbac"], snapshot["root"])
    after = _file_digest(snapshot["rbac"])

    assert before == after == report["database_snapshot_sha256"]
    assert report["mode"] == "schema_only_read_only"
    assert report["tables_discovered"] >= 7
    assert "office_scope" in report["tables"]
    assert report["tables"]["office_scope"]["columns"]
    assert report["legacy_matching_performed"] is False
    assert report["ownership_claims_made"] == 0
    assert report["migration_performed"] is False
    assert report["writes_performed"] == 0
    assert report["legacy_routes_opened"] == 0
