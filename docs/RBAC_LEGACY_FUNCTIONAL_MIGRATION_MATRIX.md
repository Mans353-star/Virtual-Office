# RBAC Legacy Route Functional Migration Matrix

- Repository: `Mans353-star/Virtual-Office`
- Authorized branch: `mintora-security-audit-hardening`
- Status: **inventory/classification only — no legacy operational route is approved for opening**
- Security rule: unmigrated routes remain default-denied. This document is not an authorization grant.

## Functional groups and resource ownership contract

A route is eligible to leave the default-deny boundary only after its handler resolves the resource from the tenant's authoritative store, obtains its immutable owner identity, maps that owner to an approved RBAC scope, and authorizes the requested action against the reloaded principal. A caller-supplied `tenant_id`, `office_id`, `department_id`, URL identifier, or legacy role string is never proof of ownership.

| Group | Route families in the legacy inventory | Resource owner that must be resolved from storage | Required scope check | Actions to test |
|---|---|---|---|---|
| Identity and tenant administration | `/api/auth/*`, `/api/account/*`, `/api/admin/tenants*`, `/api/admin/audit-integrity/*` | Tenant/user record and the target tenant's registry row; platform-admin records for platform-wide actions | Super Admin for platform-wide tenant administration; Organization Admin only for its own organization; target-user org/location/department relationship must be reloaded | list/read, create, status/password update, logout/revocation; cross-org target IDs |
| Offices and office logic | `/api/offices*`, `/api/office-logic/*`, `/api/office-factory/*` | Office row and its tenant database; office-to-department/location mapping must be authoritative | Organization Admin within org; Location Manager within location; Worker only within assigned department and only allowed reads/actions | list/read, create/update/delete, logic read/update, draft read/create/approve; foreign office IDs |
| Tasks, reviews and HR | `/api/tasks*`, `/api/manager/*`, `/api/hr/*`, `/api/approval-center/*`, `/api/human-approvals*` | Task/review/request row, its office/department relation, and any linked approval record | Scope inherited from the persisted owning office/department; approver role/action additionally checked server-side | list/read/create/update/status/run/delete, feedback, storage/export, approve/confirm/execute; foreign task/review IDs |
| Learning and institutional knowledge | `/api/learning/*`, `/api/company-brain/*` | Lesson/entry/ingestion row plus its persisted organization/location/department owner | Organization Admin manages org-wide content; Location Manager within location; Worker reads/creates only department-permitted content; approval requires explicit permission | list/read/create/approve/decision/stage; foreign content IDs |
| Gmail and connected accounts | `/api/gmail/*`, `/api/drive/*`, `/api/google-drive/*` | OAuth connection/account row, tenant binding, connection owner, and per-user access grants | RBAC principal must match owning org and allowed location/department; per-connection ACL remains an additional constraint, never a replacement for RBAC | list/read/reply/activate/visibility/access grant/revoke; guessed connection IDs and cross-user access |
| Wallet and financial operations | `/api/wallet/*`, `/api/payments/*`, `/api/admin/pricing/*` | Ledger tenant/account, wallet request/reservation/approval/proposal row, and immutable ledger owner | Tenant-facing operations confined to org scope; platform funding/pricing/reconciliation reserved for Super Admin; approval authority separately verified | read/export/create proposal/top-up, accept, approve/reject/release/decision; foreign ledger/request IDs and replay |
| Files, media, images and search | `/api/upload`, `/api/files/*`, `/api/media/*`, `/api/images/*`, `/api/search` | File/media job/task row and storage object metadata; tenant, creator and parent task/office links | Validate persisted owner and parent-resource scope before metadata or bytes are returned or mutated | list/read/upload/generate/job status/search/delete where supported; object IDs, path traversal, cross-tenant references |
| Platform reporting and compliance | `/api/admin/directory`, `/api/admin/administrators`, `/api/admin/audit`, `/api/admin/overview`, `/api/admin/usage/*`, `/api/admin/compliance/*` | Platform admin identity and platform reporting stores | Super Admin only; tenant roles denied regardless of tenant scope | read/export; query manipulation, tenant filter injection, cross-tenant aggregation |

## Mandatory authorization algorithm

1. Authenticate the session and reload the active RBAC user, active role assignment, token version, organization, location and department from the RBAC database on every request.
2. Resolve the target record by its opaque identifier from the authoritative data store. Never authorize based on a request-body scope field.
3. Derive the target record's tenant/org/location/department from persisted foreign-key relationships. If any required owner relation is missing, ambiguous, inactive or inconsistent, deny.
4. Verify the legacy identity link (where the route still uses legacy tenant storage) matches the authenticated RBAC user and the expected tenant. A link alone does not prove that a particular record belongs to the user's branch or department.
5. Apply action-specific permission: read, create, update, delete, approve, export, execute, and financial decision are distinct actions.
6. On allow, perform the operation only after authorization and within a transaction or equivalent consistency boundary where practical. On deny, return 403 (or 404 where existence concealment is deliberately required) and write an append-only audit event with actor, action, resource type/id, resolved scope, outcome and request ID. Do not log secrets or file contents.
7. Unclassified routes, unsupported methods, missing owner metadata, and unresolved resources remain denied.

## Required four-role test matrix per route and HTTP method

| Principal | Same organization | Same location | Same department | Different organization | Different location | Different department |
|---|---|---|---|---|---|---|
| Super Admin / Platform Admin | Allow only platform-authorized operations | Allow only platform-authorized operations | Allow only platform-authorized operations | Allow only platform-authorized operations | Allow only platform-authorized operations | Allow only platform-authorized operations |
| Organization Admin | Allow org-authorized operations | Allow org-authorized operations | Allow org-authorized operations | Deny | Deny | Deny |
| Location Manager | Allow within assigned location | Allow | Allow within assigned location | Deny | Deny | Deny |
| Client / Worker | Read/write only where explicitly assigned | Read/write only where explicitly assigned | Allow only permitted department actions | Deny | Deny | Deny |

For every supported `GET`, `POST`, `PUT`, `PATCH`, and `DELETE` operation, tests must include:
- authorized same-scope action;
- unauthorized action by each lower-scope role;
- cross-organization, cross-location and cross-department resource identifiers;
- forged scope values in query/body/path;
- inactive/suspended user, role, org, location and department;
- revoked token version and missing legacy identity link;
- denied-operation audit event and absence of data mutation;
- read/list/export response does not leak records outside scope.

## First migration slice — identity records (not yet closed)

A first RBAC-native identity-management slice has been added under:

- `GET /api/v2/scoped/users` and `GET /api/v2/scoped/users/<user_id>`: directory and direct-record reads resolve the target user's persisted organization/location/department and role from RBAC tables.
- `POST /api/v2/scoped/users`: creates and approves a user only after validating the requested role/scope against the caller's reloaded principal.
- `PATCH /api/v2/scoped/users/<user_id>`: changes an allowed target user's status and increments `token_version` to revoke existing sessions.
- `DELETE /api/v2/scoped/users/<user_id>`: performs a deliberate soft-delete (status `disabled`) and increments `token_version`; user history and foreign-key references are preserved.

Action policy in this slice:
- Super Admin / Platform Admin can manage tenant identities across organizations.
- Organization Admin can manage identities inside its organization, excluding the Super Admin identity.
- Location Manager can create/manage Client / Worker identities inside its assigned location only.
- Client / Worker can read its own identity record and cannot enumerate or mutate other users or create identities.

This is an RBAC-native identity group slice, not a migration of the old `/api/account/*` or `/api/admin/tenants*` handlers. Those legacy handlers remain default-denied. Direct CRUD, foreign-ID, forged-scope, worker denial, audit, and token-revocation tests were added; the new CI run is the acceptance gate. The slice must not be marked complete until the exact latest commit passes both standard and isolated Docker CI.

## Current evidence and blockers

- The legacy tenant identity schema is tenant-scoped and carries legacy role labels; it does not itself prove RBAC org/location/department ownership for every operational record.
- `legacy_identity_links` links a legacy identity to an RBAC identity and declared scope. It is not a per-resource ownership mapping.
- The current middleware keeps RBAC sessions off legacy operational endpoints and denies legacy tenant sessions by default. This boundary must remain until the above per-operation tests pass.
- The RBAC v2 reference resource `/api/v2/scoped/records` now has database-resolved read/list/create/update/delete handlers and direct four-role CRUD tests, including cross-organization, cross-location, cross-department, forged-scope, and worker non-owner mutation denials. This is a reference proof for the RBAC scope mechanism only; it does **not** migrate or prove ownership for any legacy route family below.
- The current route-inventory test proves documentation coverage, not resource ownership or authorization correctness.
- Platform usage blueprint routes have their own Super Admin callback and are not equivalent to tenant-resource scope checks.
- No route in this matrix is declared migrated or opened by this document.

## Exit criteria

- [ ] Every registered legacy API route and HTTP method assigned to exactly one functional group.
- [ ] Each operation has a verified resource owner and persisted org/location/department lineage.
- [ ] Every route has a server-side action-specific guard using the reloaded RBAC principal.
- [ ] Four-role positive/negative CRUD and cross-scope tests pass for every applicable operation.
- [ ] IDOR, forged scope, list/export leakage, replay, revoked-session and audit tests pass.
- [ ] Unclassified routes and methods remain default-denied.
- [ ] Full CI and isolated Python 3.12 Docker quality gates pass on the exact branch head.
- [ ] Independent review approves the migration; only then may Stage 3 close and Stage 4 be considered.


## Second migration slice — RBAC-native office ownership (legacy routes remain closed)

A separate RBAC-native office_scope table now owns each new scoped office. Its immutable ownership lineage is:
office_id -> organization_id -> location_id -> department_id, with foreign keys to the authoritative RBAC hierarchy and created_by linked to the RBAC user. The database rejects ownership-column updates. It is intentionally separate from the tenant-local legacy offices, office_logic_bindings, office_logic_binding_history, and office_factory_drafts tables; no legacy record is silently adopted and no legacy route is enabled.

New endpoints:
- GET /api/v2/scoped/offices: server-filtered office directory by role scope.
- POST /api/v2/scoped/offices: creates only after the server validates active organization/location/department lineage and caller scope.
- GET /api/v2/scoped/offices/<office_id>: resolves persisted owner and checks the reloaded principal.
- PATCH /api/v2/scoped/offices/<office_id>: updates title/specialty/status only; scope, creator and stable slug are immutable.
- DELETE /api/v2/scoped/offices/<office_id>: soft-disables the office, retaining ownership and audit history.

Action policy:
- Super Admin: full CRUD across valid organizations, branches and departments.
- Organization Admin: full CRUD only within its organization.
- Location Manager: full CRUD only within its assigned branch.
- Client / Worker: read only within its assigned department; all create/update/delete operations are denied.

Tests cover role CRUD, direct-ID and list isolation, cross-org/branch/department attempts, forged owner fields, immutable ownership, soft deletion and append-only denial auditing. This slice does not migrate office logic bindings, history, agents, factory drafts, or any legacy handler. Those resources remain default-denied pending their own persisted ownership mapping and CRUD proof.

No legacy route is approved or opened by this slice. Stage 3 remains open; Stage 4 remains blocked.


## Third migration slice — RBAC-owned office logic, factory drafts and agent roles

The RBAC-native child-resource layer is implemented in `office_scope_resources.py` and is registered alongside the v2 authentication blueprint. It creates a normalized `office_owned_resources` table for the resource types `logic_binding`, `factory_draft`, `agent_role`, and `reference_usage`, plus append-only `office_owned_resource_history`.

Ownership is not accepted from request data. Every request resolves the parent `office_scope` row by office ID, authorizes against its persisted organization/location/department lineage, and stores the child row with a foreign key to that office. Child resource identifiers are only valid beneath the exact office and resource type. Resource owner identifiers, type, key and creator are immutable; history is append-only.

Endpoints:
- `GET/POST /api/v2/scoped/offices/<office_id>/resources/<resource_type>`
- `GET/PATCH/DELETE /api/v2/scoped/offices/<office_id>/resources/<resource_type>/<resource_id>`
- `GET /api/v2/scoped/offices/<office_id>/resources/<resource_type>/<resource_id>/history`

Supported resource types are `logic_binding`, `factory_draft`, `agent_role`, and `reference_usage`. Agent role keys are restricted to the seven factory roles: manager, analyst, executor, monitor, research, reporter, communicator. Factory drafts follow draft -> submitted -> approved/rejected; only Super Admin and Organization Admin can approve/reject submitted drafts. Location Manager may create and submit drafts within the assigned branch. Client/Worker remains read-only for child resources in the assigned department.

Every create/update/delete/submit/approve/read/history action is audited; denied scope and approval attempts are audited as denied. Resource changes append a versioned history snapshot. The child API does not read, mutate, import or expose tenant-local legacy tables, including `office_logic_bindings`, `office_logic_binding_history`, `office_factory_drafts`, `agents`, or `office_reference_usage`. Existing legacy rows are not auto-adopted; any future adoption requires a separately reviewed, explicit mapping that proves each legacy record's parent office and immutable scope.

Tests cover child logic CRUD/history, factory draft submission and approval separation, agent-role creation, Client/Worker read-only denial, cross-branch and cross-department IDOR attempts, and immutable request ownership fields. This is an RBAC-native parallel resource layer, not a declaration that legacy office workflows have been migrated or opened. Legacy routes remain default-denied and Stage 3 remains open.
