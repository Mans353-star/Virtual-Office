# Legacy Office Migration — Read-Only Inventory and Dry-Run Plan

- Repository: `Mans353-star/Virtual-Office`
- Authorized branch: `mintora-security-audit-hardening`
- Baseline commit inspected: `73bc31a7b2459778dd1fb95f235a112da7d67b99`
- Status: **preparation / schema inventory only; no legacy data copied, updated, or deleted**
- Route policy: **all legacy operational routes remain default-denied; this document grants no route access**
- Stage gate: Stage 3 remains open; Stage 4 remains blocked.

## 1. Purpose and safety boundary

This plan prepares a read-only inventory and deterministic dry-run for the legacy office data stored in tenant-local SQLite databases. It is not a migration execution plan approval.

The dry-run must:
- Read only active tenants whose registry entry resolves through `resolve_tenant_db_path(registry_path, data_dir, tenant_id)`.
- Require the resolved path to equal the expected tenant-local `<data_dir>/<tenant_id>/office.db` path. Never accept a database path supplied by a request or report.
- Open each tenant database in SQLite read-only mode (`mode=ro`); do not call `init_db`, schema migrations, writes, vacuum, repair, or triggers.
- Emit aggregate counts, schema metadata, relationship anomalies, and opaque source identifiers only where needed for manual matching. Never emit passwords, tokens, OAuth credentials, task contents, blueprint payloads, personal data, or filesystem paths.
- Never create RBAC office/resource rows, bindings, approvals, or migration markers.
- Treat every record as **blocked** until there is explicit evidence binding that exact source office to an approved RBAC `office_scope` row.

No legacy route may be enabled as part of inventory, dry-run, matching, or migration.

## 2. Confirmed source storage and schemas

The application configures:
- `MINTORA_TENANT_DATA_DIR` (default: application-local `tenants` directory).
- `MINTORA_TENANT_REGISTRY_PATH` (default: `<tenant_data_dir>/registry.sqlite3`).
- Tenant database path resolution through `mintora_tenants.resolve_tenant_db_path`, which accepts active tenants only and rejects a registry path that does not exactly match the safe expected tenant path.
- The tenant database is `office.db` beneath the tenant directory.

The following schema definitions are confirmed in the legacy `app.py` database initializer. Column sets may have evolved through in-place migrations, so the inventory must inspect each tenant's actual `PRAGMA table_info` rather than assume every tenant has the newest schema.

| Legacy table | Confirmed columns / relationship | Inventory treatment |
|---|---|---|
| `offices` | `id` integer PK, `slug`, `specialty`, `created_at`; later migrations add `provider`, `model`, `is_active` | Source parent. Record IDs, active state, normalized slug/specialty fingerprints; no name-based ownership inference. |
| `office_logic_bindings` | `office_id` PK, `profile_office_id`, `version`, `approved_by`, `updated_at`; FK to `offices(id)` | Child candidate; compare parent existence and binding cardinality. |
| `office_logic_binding_history` | `id`, `office_id`, `profile_office_id`, `version`, `approved_by`, `created_at`; unique office/version; FK to `offices(id)` | Historical child; count versions, detect missing parents and duplicate/inconsistent version sequences. |
| `office_factory_drafts` | `id`, text `office_id`, `office_title`, `blueprint_json`, `blueprint_sha256`, `status`, `created_by`, timestamps/approver; optional sandbox evidence columns; `approved_office_id` FK to `offices(id)` | Sensitive payload. Inventory counts/status/hash validity only; never print blueprint JSON. Treat `office_id` and `approved_office_id` as separate relationships requiring explicit reconciliation. |
| `agents` | `id`, integer `office_id`, `role`, `name`, `last_model`, `created_at`; unique office/role | Child candidate; count by role and parent; never infer RBAC role assignment from legacy agent role. |
| `office_reference_usage` | Legacy table referenced by the office migration inventory; exact tenant-specific schema must be discovered from `sqlite_master` and `PRAGMA table_info` | Do not assume its columns or relationship. Classify as unresolved until the live schema and every parent link are verified. |

The legacy `office_id` integer/text values, tenant partition, office slug, title, specialty, and creator identity are **not** sufficient evidence of RBAC organization, location, or department ownership.

## 3. Target RBAC ownership model

The target side is the RBAC-native:
- `office_scope`: authoritative office with immutable `organization_id`, `location_id`, `department_id`, and `created_by` lineage.
- `office_owned_resources`: supported child types `logic_binding`, `factory_draft`, `agent_role`, and `reference_usage`, each attached to a persisted `office_scope.office_id`.
- `office_owned_resource_history`: append-only versioned history.

A `legacy_identity_links` row proves an identity association and declared user scope only. It does not prove ownership of an office or any child record. A tenant-to-organization mapping alone is also insufficient to approve an office. A distinct, reviewed mapping is required for each source office.

## 4. Dry-run phases

### D0 — Source discovery (read-only)
1. Read the tenant registry in read-only mode.
2. Enumerate tenant IDs/statuses only; resolve active tenants using the existing safe-path resolver.
3. For each resolved database, record a stable source fingerprint (tenant ID, database schema version if present, table names/columns, and a database snapshot digest computed without exporting contents).
4. Mark inactive, missing, path-mismatched, unreadable, or schema-incomplete tenants as blocked. Do not attempt repair.

### D1 — Table and row inventory (read-only)
For each tenant, inspect `sqlite_master`, `PRAGMA table_info`, indexes and foreign-key declarations. Record:
- existence and row count for each known legacy office table;
- counts by safe status/role values where available;
- office count and active/inactive count;
- child counts per source office;
- rows with null, blank, malformed, or unresolved parent IDs;
- duplicate logical keys, conflicting slugs, invalid hashes, broken foreign-key references and inconsistent history versions;
- all discovered columns that differ between tenant databases.

Do not expose draft payloads, agent names, emails, credentials, task details, or file contents in the report.

### D2 — Ownership evidence reconciliation (no automatic adoption)
A source office is eligible for manual review only when all of the following can be evidenced:
1. The source tenant is active and its database path passed the safe resolver.
2. The exact source office row exists in that database.
3. An authorized reviewer has explicitly identified the target RBAC `office_scope.office_id`.
4. Target office is active and its persisted organization/location/department hierarchy is internally valid.
5. Evidence demonstrates that the exact source office belongs to the target org/location/department. Tenant ID, office ID, slug, title, specialty, creator, or a legacy user link alone do not meet this test.
6. The source and target snapshots are recorded, and the reviewer and evidence reference are attributable.

If any item is absent, contradictory, ambiguous, or stale, classify the office and all dependent children as `BLOCKED_MANUAL_REVIEW`.

### D3 — Child-by-child match assessment
- Logic binding: match the exact source office and preserve every history version; verify profile reference identity and approval actor mapping. Do not flatten history into the current binding.
- Factory draft: match exact source office relation; validate stored digest against the payload in memory without emitting the payload; retain draft/approved/rejected state and approval provenance. Ambiguous `office_id` versus `approved_office_id` links are blocked.
- Agent: verify the exact parent office and supported role key; do not convert an agent into a user or RBAC role assignment.
- Reference usage: first establish the actual table schema and exact parent relation; unresolved task-only or office-less records are quarantined.
- For every child row, verify source parent exists, target parent is the approved mapping, and no duplicate target key would be created. Preserve source identity and provenance in the proposed mapping.

### D4 — Deterministic report
The dry-run report must include:
- baseline branch commit and run timestamp;
- tenant counts: discovered / active / inactive / safely resolved / blocked;
- per-table aggregate counts and schema fingerprints;
- source offices: total / active / inactive / orphaned / eligible-for-review / blocked;
- child rows by type: total / linked / orphaned / ambiguous / duplicate / eligible-for-review / blocked;
- exact blocker reason codes (no sensitive payloads);
- source and target snapshot digests;
- proposed one-to-one office mappings and child mappings, each with evidence reference;
- a clear statement: `writes_performed=0`, `legacy_routes_opened=0`.

A dry run is reproducible only if identical source snapshot, target snapshot, mapping evidence, and code version yield the same classifications and report digest.

## 5. Mandatory mapping evidence record

Before any future copy, require a reviewed record containing:
- `legacy_tenant_id`
- `legacy_office_id`
- `target_office_id`
- `target_organization_id`, `target_location_id`, `target_department_id` (copied from the persisted target office, never caller-supplied)
- source database snapshot digest
- target ownership snapshot digest
- evidence reference and review notes
- `approved_by` (RBAC Super Admin / Platform Admin identity)
- approval timestamp and mapping version

Enforce uniqueness on the source tenant+office pair and on the target office mapping as appropriate. A mapping cannot be edited silently; corrections require a new reviewed version and audit event.

## 6. Future migration gate — separate approval required

A later write-enabled migration must be a separate command/workflow, not a mode flag that can accidentally turn the dry-run into a writer. It must:
1. Re-resolve the active tenant and safe database path immediately before reading.
2. Recompute and compare source/target snapshot digests; abort on drift.
3. Revalidate every approved mapping and target office lineage inside the transaction.
4. Be idempotent with unique source provenance keys; refuse conflicting pre-existing target records.
5. Copy only supported records into `office_owned_resources`, preserving original source IDs, timestamps, status, approval provenance, and all available history in a separately auditable provenance envelope.
6. Never overwrite an existing RBAC-native resource or target ownership.
7. Write append-only audit events for each migrated record and each rejection.
8. Verify row counts, hashes, relationships, state transitions and history parity after copy.
9. Leave the source tenant database unchanged.
10. Keep all legacy routes default-denied. Route migration is a later independent task requiring per-method authorization and four-role CRUD/IDOR tests.

No migration write is permitted until a human explicitly approves the exact dry-run report digest and mapping set.

## 7. Acceptance checklist

- [ ] Every active tenant resolves through the safe path resolver.
- [ ] Every tenant database is opened read-only.
- [ ] Actual per-tenant schemas are captured; schema drift is reported.
- [ ] Every legacy office and child row is counted exactly once.
- [ ] Orphans, duplicates, ambiguous IDs and inconsistent history are classified.
- [ ] Every proposed office mapping has explicit evidence for the exact org/location/department.
- [ ] No user identity link is treated as office ownership proof.
- [ ] No source or target writes occur during dry-run.
- [ ] No sensitive payload or credential appears in the report or logs.
- [ ] Repeated dry-run over unchanged snapshots is deterministic.
- [ ] Unit tests cover path mismatch, inactive tenant, read-only enforcement, schema drift, orphan children, ambiguous draft links, duplicate mapping, target scope mismatch, snapshot drift and zero-write guarantee.
- [ ] Full CI and isolated Docker tests pass on the exact commit.
- [ ] Independent security review and explicit human approval are recorded.
- [ ] Legacy routes remain default-denied; Stage 3 remains open and Stage 4 blocked.

## 8. Current evidence limitation

The repository source establishes the schema and safe path-resolution mechanism, but the connected GitHub source does not provide access to deployed tenant SQLite files. Therefore this preparation document reports **schema-level inventory only**. It does not claim actual tenant counts, source row counts, successful ownership matches, or a completed live dry-run. Those figures can only be produced by executing a read-only inventory against the authorized isolated tenant-data environment.

## 9. Revised execution path — current-schema-only inventory (2026-12-27)

The operator has confirmed that the historical tenant registry (`registry.sqlite3`), historical RBAC database, and legacy tenant `office.db` snapshots are unavailable and cannot currently be supplied. Therefore the historical D0–D3 source discovery, legacy row counting, office ownership matching, and source-to-target reconciliation are **suspended**. Do not manufacture substitutes or use ZIP archives, fixture data, or production databases as replacements.

The next permitted activity is a strictly read-only structural inventory of one caller-supplied **current, isolated SQLite database** using the CLI's `--schema-only-db` mode. This mode:
- requires only `--isolated-root`, `--schema-only-db`, and `--output`;
- inspects `sqlite_master`, actual table columns, column metadata, foreign keys, indexes, and aggregate row counts;
- reports a schema fingerprint, database snapshot digest, and foreign-key violations;
- does not read row contents, infer ownership, reconcile historical identities, or claim legacy office matches;
- opens SQLite with `mode=ro`, `immutable=1`, and `PRAGMA query_only=ON`, and verifies the database digest is unchanged;
- rejects paths outside the isolated root and non-empty WAL files;
- records `legacy_matching_performed=false`, `ownership_claims_made=0`, `migration_performed=false`, `writes_performed=0`, and `legacy_routes_opened=0`.

Invocation (paths are placeholders):
```text
python tools/legacy_office_inventory.py \
  --isolated-root /path/to/current-isolated-copy \
  --schema-only-db /path/to/current-isolated-copy/current.sqlite3 \
  --output /path/to/current-isolated-copy/reports/current-schema-inventory.json
```

If no current isolated SQLite database is available, the CLI must not be run against historical fixtures or live/production data. In that case the only supported result is a source-code/schema-definition review, clearly labelled as static analysis and not as a runtime database inventory. The legacy dry-run mode remains unavailable until all historical inputs are restored through an authorized isolated source.

**Gate status:** legacy matching and migration remain unapproved and unperformed; all legacy routes remain default-denied; Stage 3 remains open; Stage 4 remains blocked. Await further direction after the current-schema report (or a clear statement that no current isolated database is available).
