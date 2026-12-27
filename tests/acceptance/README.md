# RBAC Acceptance QA — Baseline v1.0

This package is an independent, API-level acceptance suite for the approved RBAC Acceptance Test Baseline v1.0.

## Safety boundary

- Every test creates fresh SQLite files beneath pytest's `tmp_path`.
- All identities, organizations, locations, departments, offices, records, and child resources are synthetic.
- The suite constructs a minimal Flask application with `register_auth_v2`; it does not import or start the production WSGI runtime.
- It does not open tenant registries, legacy tenant databases, uploaded office databases, production databases, or external services.
- No migration, deployment, legacy-route enablement, or Stage 4 action is performed.
- The only direct SQL writes are to the disposable test database to validate a foreign-key rejection; application authorization is otherwise exercised through HTTP requests.

## Run

From the repository root:

```bash
python -m pytest -q tests/acceptance
```

Run with a machine-readable report:

```bash
python -m pytest -q tests/acceptance --junitxml=rbac-acceptance-junit.xml
```

## Synthetic topology

- Organization A: Org Admin, Branch A1, Branch A2.
- Organization B: separate organization and branch.
- Branch A1: Department A1 and Department A2.
- Branch A2: Department A3.
- Organization B / Branch B1: Department B1.
- Principals: Platform Admin / Super Admin, Organization Admin, Location Manager, Worker in Department A1, Client in Department A2.
- Worker and Client are distinct test identities assigned the same persisted `client_worker` role key, because that is the current RBAC role model.

## Acceptance coverage

| Baseline area | Automated evidence |
|---|---|
| Platform Admin / Super Admin | Authenticated API session, admin endpoint access, cross-organization record access |
| Organization Admin | Same-organization CRUD and explicit cross-organization denial |
| Location Manager | Branch-wide access across departments and denial outside assigned branch |
| Worker / Client | Department isolation, worker record ownership, read-only child-resource behavior |
| Parent-child inheritance | Office scope controls child-resource list/read/mutation |
| Orphan prevention | Missing parent rejected by API and FK constraint in disposable DB |
| Tampering / IDOR | Forged scope, foreign office ID, unauthorized direct resource IDs |
| Audit evidence | Denied API attempts create corresponding append-only audit events |

## Result interpretation

- **PASS**: expected HTTP result and required persisted audit evidence both match.
- **FAIL**: any unexpected status, data exposure, unauthorized mutation, missing required audit event, or orphan row.
- **BLOCKED**: environment or fixture cannot safely establish the isolated test context. A blocked test is not a pass.

This suite is an executable subset of Baseline v1.0. It does not claim that every legacy route or every resource family in the full acceptance matrix has been migrated or approved. Legacy APIs remain default-deny; Stage 3 remains open and Stage 4 remains closed until the full baseline gates are independently satisfied.
