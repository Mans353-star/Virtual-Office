"""Authoritative six-table SQLite schema for the Dynamic Component Registry.

Importing this module never executes DDL. Runtime code only opens a pre-provisioned,
dedicated DCR database. The two provisioning helpers are restricted to a new isolated
Staging database or a disposable test database; neither performs migrations.
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path

DCR_SCHEMA_VERSION = "1.0"
EXPECTED_TABLES = frozenset({
    "registry_components",
    "component_versions",
    "component_dependencies",
    "component_test_gates",
    "component_adr_logs",
    "component_audit_logs",
})

DCR_SCHEMA_SQL = r"""
CREATE TABLE component_adr_logs (
    id TEXT PRIMARY KEY,
    adr_code TEXT UNIQUE NOT NULL,
    component_id TEXT NOT NULL REFERENCES registry_components(id),
    decision_status TEXT NOT NULL CHECK(decision_status IN ('proposed','accepted','rejected','superseded')),
    rationale TEXT NOT NULL,
    is_legacy_exception INTEGER DEFAULT 0,
    approved_by TEXT,
    decided_at TEXT
);

CREATE TABLE registry_components (
    id TEXT PRIMARY KEY,
    slug TEXT UNIQUE NOT NULL,
    component_type TEXT NOT NULL CHECK(component_type IN ('office','logic','tool','skill')),
    status TEXT NOT NULL CHECK(status IN ('draft','testing','active','deprecated','blocked')),
    registration_channel TEXT NOT NULL DEFAULT 'admin_platform',
    legacy_path_blocked INTEGER NOT NULL DEFAULT 1 CHECK(legacy_path_blocked IN (0,1)),
    ui_display_name TEXT,
    ui_masked INTEGER NOT NULL DEFAULT 1 CHECK(ui_masked IN (0,1)),
    adr_id TEXT REFERENCES component_adr_logs(id),
    active_version_id TEXT REFERENCES component_versions(id)
);

CREATE TABLE component_versions (
    id TEXT PRIMARY KEY,
    component_id TEXT NOT NULL REFERENCES registry_components(id) ON DELETE CASCADE,
    version TEXT NOT NULL,
    schema_format TEXT NOT NULL CHECK(schema_format IN ('json','yaml','markdown')),
    config_payload TEXT NOT NULL,
    checksum_sha256 TEXT NOT NULL,
    is_rollback_target INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL,
    created_at TEXT,
    UNIQUE(component_id, version)
);

CREATE TABLE component_dependencies (
    id TEXT PRIMARY KEY,
    parent_id TEXT NOT NULL REFERENCES registry_components(id) ON DELETE CASCADE,
    dependency_id TEXT NOT NULL REFERENCES registry_components(id) ON DELETE RESTRICT,
    min_version TEXT,
    is_required INTEGER NOT NULL DEFAULT 1,
    UNIQUE(parent_id, dependency_id),
    CHECK(parent_id != dependency_id)
);

CREATE TABLE component_test_gates (
    id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES component_versions(id) ON DELETE CASCADE,
    unit_coverage_pct REAL CHECK(unit_coverage_pct >= 0 AND unit_coverage_pct <= 100),
    static_checks_passed INTEGER CHECK(static_checks_passed IN (0,1)),
    security_scan_passed INTEGER CHECK(security_scan_passed IN (0,1)),
    staging_test_passed INTEGER CHECK(staging_test_passed IN (0,1)),
    roadmap_triple_check INTEGER CHECK(roadmap_triple_check IN (0,1)),
    gate_status TEXT NOT NULL CHECK(gate_status IN ('pending','passed','failed')),
    evaluated_at TEXT
);

CREATE TABLE component_audit_logs (
    id TEXT PRIMARY KEY,
    component_id TEXT REFERENCES registry_components(id),
    action TEXT NOT NULL CHECK(action IN ('create','update','activate','block','legacy_denied')),
    actor_id TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    channel TEXT NOT NULL,
    metadata_json TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX idx_comp_type_status ON registry_components(component_type, status);
CREATE INDEX idx_comp_slug ON registry_components(slug);
CREATE INDEX idx_ver_comp_created ON component_versions(component_id, created_at);
CREATE INDEX idx_dep_parent ON component_dependencies(parent_id);
CREATE INDEX idx_dep_target ON component_dependencies(dependency_id);
CREATE INDEX idx_gate_version_status ON component_test_gates(version_id, gate_status);
CREATE INDEX idx_audit_comp_time ON component_audit_logs(component_id, created_at);
CREATE INDEX idx_audit_action ON component_audit_logs(action);

CREATE TRIGGER registry_active_version_insert
BEFORE INSERT ON registry_components
WHEN NEW.active_version_id IS NOT NULL
 AND NOT EXISTS (
    SELECT 1 FROM component_versions
    WHERE id=NEW.active_version_id AND component_id=NEW.id
 )
BEGIN
    SELECT RAISE(ABORT, 'active version must belong to its component');
END;

CREATE TRIGGER registry_active_version_update
BEFORE UPDATE OF active_version_id ON registry_components
WHEN NEW.active_version_id IS NOT NULL
 AND NOT EXISTS (
    SELECT 1 FROM component_versions
    WHERE id=NEW.active_version_id AND component_id=NEW.id
 )
BEGIN
    SELECT RAISE(ABORT, 'active version must belong to its component');
END;

CREATE TRIGGER component_audit_no_update
BEFORE UPDATE ON component_audit_logs
BEGIN
    SELECT RAISE(ABORT, 'component audit logs are append-only');
END;

CREATE TRIGGER component_audit_no_delete
BEFORE DELETE ON component_audit_logs
BEGIN
    SELECT RAISE(ABORT, 'component audit logs are append-only');
END;
"""


def validate_dcr_schema(conn: sqlite3.Connection) -> dict:
    tables = frozenset(
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    )
    if tables != EXPECTED_TABLES:
        raise RuntimeError("dcr_schema_table_set_mismatch")
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise RuntimeError("dcr_schema_integrity_check_failed")
    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise RuntimeError("dcr_schema_foreign_key_check_failed")
    indexes = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
        )
    }
    required_indexes = {
        "idx_comp_type_status", "idx_comp_slug", "idx_ver_comp_created",
        "idx_dep_parent", "idx_dep_target", "idx_gate_version_status",
        "idx_audit_comp_time", "idx_audit_action",
    }
    if not required_indexes.issubset(indexes):
        raise RuntimeError("dcr_schema_index_set_incomplete")
    return {
        "schema_version": DCR_SCHEMA_VERSION,
        "tables": sorted(tables),
        "indexes": sorted(required_indexes),
        "integrity_check": "ok",
        "foreign_key_violations": 0,
    }


def _safe_new_database_path(path: str, root: str, protected_paths=()) -> Path:
    target = Path(path).expanduser().resolve()
    allowed_root = Path(root).expanduser().resolve()
    if target == allowed_root or allowed_root not in target.parents:
        raise ValueError("dcr_database_path_outside_isolated_root")
    if target.exists() or target.is_symlink():
        raise FileExistsError("dcr_database_already_exists_refusing_overwrite")
    for protected in protected_paths:
        if protected and target == Path(protected).expanduser().resolve():
            raise ValueError("dcr_database_matches_protected_database")
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _create_new_database(target: Path) -> dict:
    conn = sqlite3.connect(str(target))
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(DCR_SCHEMA_SQL)
        conn.commit()
        return validate_dcr_schema(conn)
    except Exception:
        conn.rollback()
        try:
            target.unlink()
        except OSError:
            pass
        raise
    finally:
        conn.close()


def _environment_protected_paths():
    names = (
        "MINTORA_RBAC_DB_PATH", "MINTORA_PLATFORM_ADMIN_DB_PATH",
        "MINTORA_TENANT_REGISTRY_PATH", "MINTORA_LEGACY_DB_PATH",
        "MINTORA_PRODUCTION_DB_PATH", "MINTORA_DB_PATH",
    )
    return [os.environ.get(name) for name in names if os.environ.get(name)]


def initialize_dcr_test_database(path: str, protected_paths=()) -> dict:
    """Create a brand-new DCR database only under the OS temp root in test mode."""
    if os.environ.get("MINTORA_ENV", "").strip().lower() != "test":
        raise PermissionError("dcr_test_database_requires_test_environment")
    target = _safe_new_database_path(path, tempfile.gettempdir(), [*protected_paths, *_environment_protected_paths()])
    return _create_new_database(target)


def initialize_dcr_staging_database(path: str, staging_root: str, protected_paths=()) -> dict:
    """Provision a new isolated Staging DCR database; never migrate an existing file."""
    if os.environ.get("MINTORA_ENV", "").strip().lower() != "staging":
        raise PermissionError("dcr_staging_database_requires_staging_environment")
    if os.environ.get("MINTORA_DCR_STAGING_INIT", "").strip() != "1":
        raise PermissionError("explicit_dcr_staging_initialization_flag_required")
    target = _safe_new_database_path(path, staging_root, [*protected_paths, *_environment_protected_paths()])
    return _create_new_database(target)
