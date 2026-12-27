"""Declarative DCR schema contract. Importing this module never executes DDL.

The SQL is intentionally not applied at startup. Provisioning a dedicated DCR database
requires a separately approved change and an explicitly isolated database target.
"""
DCR_SCHEMA_VERSION = "1.0"

DCR_SCHEMA_SQL = r"""
CREATE TABLE dcr_components (
    component_id TEXT PRIMARY KEY,
    component_key TEXT NOT NULL,
    component_type TEXT NOT NULL CHECK(component_type IN
        ('office_definition','logic_definition','tool_definition','skill_definition','configuration_bundle')),
    display_name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    owner_scope_type TEXT NOT NULL CHECK(owner_scope_type IN ('platform','organization','location','department')),
    organization_id TEXT,
    location_id TEXT,
    department_id TEXT,
    created_by TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','active','disabled','revoked')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK(
      (owner_scope_type='platform' AND organization_id IS NULL AND location_id IS NULL AND department_id IS NULL)
      OR (owner_scope_type='organization' AND organization_id IS NOT NULL AND location_id IS NULL AND department_id IS NULL)
      OR (owner_scope_type='location' AND organization_id IS NOT NULL AND location_id IS NOT NULL AND department_id IS NULL)
      OR (owner_scope_type='department' AND organization_id IS NOT NULL AND location_id IS NOT NULL AND department_id IS NOT NULL)
    )
);

CREATE TABLE dcr_component_versions (
    version_id TEXT PRIMARY KEY,
    component_id TEXT NOT NULL REFERENCES dcr_components(component_id) ON DELETE RESTRICT,
    version_number TEXT NOT NULL,
    manifest_version TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL CHECK(length(manifest_sha256)=64),
    manifest_json TEXT NOT NULL,
    lifecycle_state TEXT NOT NULL DEFAULT 'quarantined' CHECK(lifecycle_state IN
        ('quarantined','pending_validation','validating','testing','pending_approval','approved','active','rejected','disabled','revoked','quarantined_failed')),
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(component_id, version_number)
);

CREATE TABLE dcr_artifacts (
    artifact_id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL UNIQUE REFERENCES dcr_component_versions(version_id) ON DELETE RESTRICT,
    artifact_sha256 TEXT NOT NULL CHECK(length(artifact_sha256)=64),
    media_type TEXT NOT NULL CHECK(media_type='application/json'),
    size_bytes INTEGER NOT NULL CHECK(size_bytes BETWEEN 1 AND 262144),
    artifact_json TEXT NOT NULL,
    storage_state TEXT NOT NULL DEFAULT 'quarantined' CHECK(storage_state IN ('quarantined','verified','rejected')),
    created_at TEXT NOT NULL
);

CREATE TABLE dcr_gate_runs (
    gate_run_id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES dcr_component_versions(version_id) ON DELETE RESTRICT,
    gate_type TEXT NOT NULL CHECK(gate_type IN ('schema','static_security','scope','acceptance','approval','activation')),
    result TEXT NOT NULL CHECK(result IN ('PASS','FAIL','BLOCKED')),
    evidence_sha256 TEXT,
    report_json TEXT NOT NULL DEFAULT '{}',
    actor_user_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE dcr_lifecycle_events (
    event_id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES dcr_component_versions(version_id) ON DELETE RESTRICT,
    previous_state TEXT,
    new_state TEXT NOT NULL,
    actor_user_id TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    evidence_sha256 TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE dcr_audit_events (
    audit_id TEXT PRIMARY KEY,
    event_timestamp TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    actor_user_id TEXT,
    effective_role TEXT,
    organization_id TEXT,
    location_id TEXT,
    department_id TEXT,
    component_id TEXT,
    version_id TEXT,
    action TEXT NOT NULL,
    decision TEXT NOT NULL CHECK(decision IN ('allow','deny','failure')),
    reason_code TEXT NOT NULL,
    evidence_sha256 TEXT,
    previous_event_hash TEXT,
    event_hash TEXT NOT NULL UNIQUE
);

CREATE INDEX idx_dcr_components_scope ON dcr_components(
    owner_scope_type, organization_id, location_id, department_id, status
);
CREATE UNIQUE INDEX uq_dcr_component_platform_key ON dcr_components(component_key)
    WHERE owner_scope_type='platform';
CREATE UNIQUE INDEX uq_dcr_component_org_key ON dcr_components(organization_id,component_key)
    WHERE owner_scope_type='organization';
CREATE UNIQUE INDEX uq_dcr_component_location_key ON dcr_components(organization_id,location_id,component_key)
    WHERE owner_scope_type='location';
CREATE UNIQUE INDEX uq_dcr_component_department_key ON dcr_components(organization_id,location_id,department_id,component_key)
    WHERE owner_scope_type='department';
CREATE INDEX idx_dcr_versions_component ON dcr_component_versions(component_id, created_at);
CREATE INDEX idx_dcr_artifacts_digest ON dcr_artifacts(artifact_sha256);
CREATE INDEX idx_dcr_gate_runs_version ON dcr_gate_runs(version_id, gate_type, created_at);
CREATE INDEX idx_dcr_lifecycle_version ON dcr_lifecycle_events(version_id, created_at);
CREATE INDEX idx_dcr_audit_actor_time ON dcr_audit_events(actor_user_id, event_timestamp);
CREATE INDEX idx_dcr_audit_component_time ON dcr_audit_events(component_id, event_timestamp);

CREATE TRIGGER dcr_audit_no_update BEFORE UPDATE ON dcr_audit_events
BEGIN SELECT RAISE(ABORT, 'DCR audit is append-only'); END;
CREATE TRIGGER dcr_audit_no_delete BEFORE DELETE ON dcr_audit_events
BEGIN SELECT RAISE(ABORT, 'DCR audit is append-only'); END;
"""
