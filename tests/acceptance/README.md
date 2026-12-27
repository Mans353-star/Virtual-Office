# RBAC Acceptance QA — Baseline v1.0, expanded resource coverage

This package is an independent, API-level acceptance suite for the approved RBAC Acceptance Test Baseline v1.0. It tests the RBAC-native resource surfaces and proves that the ten legacy office-database resource families remain closed until separately migrated.

## Safety boundary

- Every direct RBAC test creates fresh SQLite files beneath pytest's `tmp_path`.
- The legacy-boundary test starts the application in a child process with the explicit ephemeral sandbox confirmation and a dedicated `mintora-sandbox-*` directory beneath pytest's temporary root.
- All users, organizations, locations, departments, offices, child resources, and probe requests are synthetic.
- The child process disables `MINTORA_TEST_ALLOW_LEGACY_API`; it does not call `initialize_runtime`, seed a tenant, or open any legacy tenant database.
- No production database, uploaded office database, external provider, or production credential is accessed.
- No migration, deployment, legacy-route enablement, or Stage 4 action is performed.
- Direct SQL writes occur only in disposable test databases to activate synthetic test identities and validate database constraints/triggers.

## Run

From the repository root:

```bash
python -m pytest -q tests/acceptance
```

Run with a machine-readable report:

```bash
python -m pytest -q tests/acceptance --junitxml=rbac-acceptance-junit.xml
```

## Ten legacy resource families

| Legacy resource | Legacy API probe | Acceptance expectation |
|---|---|---|
| `offices` | `GET /api/offices` | 403 `rbac_api_boundary` |
| `agents` | Embedded in `GET /api/offices` | 403 `rbac_api_boundary` |
| `tasks` | `GET /api/tasks` | 403 `rbac_api_boundary` |
| `agent_runs` | `POST /api/tasks/777/run` | 403 `rbac_api_boundary` |
| `task_log` | `GET /api/tasks/777/log` | 403 `rbac_api_boundary` |
| `attachments` | `POST /api/upload` | 403 `rbac_api_boundary` |
| `task_files` | `GET /api/files` | 403 `rbac_api_boundary` |
| `hr_requests` | `GET /api/hr/requests` | 403 `rbac_api_boundary` |
| `manager_reviews` | `GET /api/manager/reviews` | 403 `rbac_api_boundary` |
| `voice_profile` | `GET /api/voice` | 403 `rbac_api_boundary` |

The boundary test runs read/write probes as applicable for these families, as Organization Admin, Location Manager, Worker, Client, and Platform/Super Admin (75 requests), plus one stale pre-RBAC Platform Admin cookie probe (76 denials total). Every denial must create an append-only RBAC audit event. This proves default-deny behavior; it does **not** migrate or authorize any legacy resource route.

## RBAC-native ownership and inheritance coverage

- `/api/v2/scoped/users`: role-specific identity scope and status operations.
- `/api/v2/scoped/offices`: office ownership derives from persisted organization/location/department lineage.
- `/api/v2/scoped/records`: persisted-owner CRUD and worker non-owner denial.
- `office_owned_resources`: all four supported child types are tested: `logic_binding`, `factory_draft`, `agent_role`, and `reference_usage`.
- Child resources are resolved under the exact office and type. Tests cover department/branch/organization boundaries, forged owner fields, IDOR, disabled parents, orphan rejection, history versioning, and append-only audit/history triggers.
- Factory draft tests cover `draft → submitted → approved`, unauthorized approval, and final-state immutability.

## Result interpretation

- **PASS**: expected HTTP result, persisted scope, and required audit/history evidence all match.
- **FAIL**: unexpected status, data exposure, unauthorized mutation, missing audit event, mutable audit/history row, or orphan row.
- **BLOCKED**: environment or fixture cannot safely establish the isolated test context. A blocked test is not a pass.

The four child resource types are the current RBAC-native office-owned implementation. The remaining legacy resource families are deliberately denied; their denial is not evidence that their underlying data models have been migrated. Stage 3 remains open, all legacy operational routes remain default-denied, and Stage 4 remains closed until every resource's ownership, action guards, CRUD tests, audit evidence, and independent review pass.
