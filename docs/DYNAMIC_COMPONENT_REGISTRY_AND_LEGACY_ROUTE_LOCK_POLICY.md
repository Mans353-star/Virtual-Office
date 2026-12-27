# Dynamic Component Registry and Permanent Legacy Operational Route Lock Policy

- **Project:** Mintora App & Web
- **Repository:** `Mans353-star/Virtual-Office`
- **Authorized branch:** `mintora-security-audit-hardening`
- **Policy status:** approved governance and architecture policy; implementation is not claimed by this document
- **Supersedes:** no prior security gate; this document adds the dynamic-component operating model without weakening existing RBAC controls
- **Related records:** `RBAC_LEGACY_ROUTE_INVENTORY.md`, `RBAC_LEGACY_FUNCTIONAL_MIGRATION_MATRIX.md`, `tests/acceptance/README.md`, `RBAC_LEGACY_OFFICE_DRY_RUN_PLAN.md`

## 1. Binding decisions and scope

This policy establishes the following rules for all future Mintora expansion:

1. Stage 4 remains **CLOSED**. Uploading a component, passing static validation, or receiving an administrative approval does not open Stage 4.
2. Stage 3 is **closed to direct source-code modifications under this operating policy**. New offices, business logic, tools, and skills must be represented and administered as versioned configuration/component files through the server-side administration platform. This statement does not falsely certify that every Stage 3 resource migration or acceptance criterion has been completed.
3. No uploaded component may execute or become operational merely because it was uploaded, parsed, or stored.
4. Every uploaded component begins in quarantine/pending state and remains non-operational until all applicable validation, isolated testing, security, acceptance, and approval gates pass.
5. The ten legacy resource families and their operational handlers remain permanently retired from operational use. Their handlers must not be reopened, re-enabled by feature flag, or used as a fallback. Future functionality must be implemented through separately named RBAC-native interfaces and persisted ownership models.
6. No legacy data migration, adoption, synchronization, or implicit import is authorized by this policy. Any future migration requires a separate, explicitly approved migration plan and evidence package. A migration must never require reopening a legacy operational route.
7. All allow/deny decisions, uploads, validation outcomes, approvals, activation, revocation, and administrative overrides must be recorded in append-only audit evidence.

This is a documentation/policy change. It does not assert that a Dynamic Component Registry, upload UI, validator, sandbox runner, or activation service has already been implemented.

## 2. Permanent legacy operational route lock

### 2.1 Ten resource families

The independent acceptance baseline identifies these ten legacy resource families:

| # | Legacy resource family | Representative legacy surface | Policy |
|---:|---|---|---|
| 1 | `offices` | `/api/offices` | Permanently deny operational use |
| 2 | `agents` | Legacy agents embedded in office operations | Permanently deny operational use |
| 3 | `tasks` | `/api/tasks` | Permanently deny operational use |
| 4 | `agent_runs` | Legacy task-run handlers | Permanently deny operational use |
| 5 | `task_log` | `/api/tasks/<id>/log` | Permanently deny operational use |
| 6 | `attachments` | `/api/upload` | Permanently deny operational use |
| 7 | `task_files` | `/api/files` and legacy file handlers | Permanently deny operational use |
| 8 | `hr_requests` | `/api/hr/requests` | Permanently deny operational use |
| 9 | `manager_reviews` | `/api/manager/reviews` | Permanently deny operational use |
| 10 | `voice_profile` | `/api/voice` | Permanently deny operational use |

The route inventory separately records 107 legacy API routes in `app.py` (108 Flask decorators including the documented non-API entry). The ten resource families are acceptance-test groupings, not a claim that only ten URL patterns exist. Every legacy operational route and method in the route inventory remains denied, including unclassified and newly discovered legacy handlers.

### 2.2 No reopening and no fallback

- No legacy operational route may be removed from the deny boundary, allowlisted, exposed through a proxy, or reactivated by environment variable, tenant setting, administrator setting, or compatibility flag in a non-test runtime.
- Test-only compatibility switches are not production authorization and must never be enabled in deployed environments.
- No new RBAC-native endpoint may call a legacy operational handler as an internal fallback or proxy.
- New functionality receives a new RBAC-native API surface, with resource ownership derived from persisted records and verified on the server for every request.
- Legacy route retirement is permanent even if a replacement is later implemented. A replacement does not revive the old URL or handler.
- Existing narrowly scoped authentication/session recovery and logout behavior, and the already documented Super Admin platform-reporting allowlist, are not grants to legacy tenant operational resources. Their exact scope must remain explicit and must not expand by inference. All other legacy operational requests are denied.
- A denial must return the established boundary response (currently 403 `rbac_api_boundary` where applicable) and append an audit event. Failure to write required audit evidence is a security failure, not a successful denial.

### 2.3 Acceptance evidence

The approved independent acceptance baseline documents 76 isolated denial probes: 75 probes across the five principals and ten resource families, plus one stale pre-RBAC Platform Admin session probe. It requires append-only audit evidence for each denial. These tests prove the deny boundary; they do not prove that all ten legacy data models have been migrated.

The current RBAC-native office-owned child resource implementation covers `logic_binding`, `factory_draft`, `agent_role`, and `reference_usage` beneath persisted `office_scope`. This limited implementation must not be represented as migration of the ten legacy families.

## 3. Dynamic Component Registry — target architecture

The Dynamic Component Registry (DCR) is the intended control plane for adding and administering components without direct edits to application source code. The registry is a versioned catalogue and lifecycle controller; it is not an unrestricted code loader.

### 3.1 Component classes

The registry may manage these declarative component classes:

- **Office definitions:** office identity, title, specialty, version, lifecycle state, and references to approved configuration.
- **Logic definitions:** validated declarative rules/workflows executed only by a constrained, allowlisted runtime. Arbitrary uploaded Python, JavaScript, shell commands, native binaries, dynamic imports, or eval-like execution are prohibited.
- **Tool definitions:** schemas for inputs/outputs, capability declarations, resource scopes, timeout and quota policies, and references to pre-approved server-side adapters. Uploading a tool definition cannot create a new server-side capability.
- **Skill definitions:** metadata, instructions, compatible tool references, version constraints, declared dependencies, and permission requirements. A skill cannot grant itself permissions or silently install executable dependencies.
- **Configuration bundles:** typed settings consumed by already deployed, reviewed application capabilities.

A component requiring a new privileged server capability, new database schema, new executable runtime, or source-code change is **out of scope for upload-only administration**. It must be separately designed, reviewed, and authorized through the project's source-change governance; the upload mechanism must not bypass the Stage 3 source-change lock.

### 3.2 Registry record

Every component version must have an immutable registry record with, at minimum:

- stable `component_id` and immutable `version_id`;
- component type and schema version;
- display name and non-executable description;
- organization/location/department ownership scope, where applicable;
- uploader identity, effective RBAC role, and upload timestamp;
- original artifact digest (SHA-256), stored-object identifier, and size;
- parsed/normalized manifest digest;
- declared dependencies and compatible runtime/API versions;
- declared capabilities and requested permissions;
- validation, test, security-scan, acceptance, and approval evidence references;
- lifecycle state and state-transition history;
- approver identity and approval timestamp;
- activation target, activation timestamp, and revocation/rollback metadata.

Ownership is assigned from the authenticated uploader and server-side scope resolution. Client-supplied owner IDs are never authoritative. A platform-wide component requires an explicit Super Admin scope decision; tenant components cannot cross organization, location, or department boundaries.

### 3.3 Artifact storage and integrity

- Preserve the uploaded original as an immutable quarantined artifact.
- Store parsed/normalized output separately from the original.
- Calculate and verify SHA-256 at upload, before testing, and before activation.
- Reject path traversal, archive traversal, symlinks, unexpected file types, oversized files, malformed encodings, duplicate manifest keys, and undeclared files.
- Do not place uploaded files in executable application directories, import paths, web roots, or shared writable runtime paths.
- Do not expose secrets, credentials, environment variables, filesystem paths, or raw sensitive payloads in registry listings, logs, or test reports.
- A changed artifact is a new version and must repeat the complete lifecycle. No in-place mutation of an approved version is allowed.

## 4. Component lifecycle and activation gates

The lifecycle is stateful and server-controlled:

`uploaded → quarantined → pending_validation → validating → testing → pending_approval → approved → active`

Terminal or exceptional states include `rejected`, `disabled`, `revoked`, and `quarantined_failed`. A failed gate cannot be skipped. Re-submission creates a new immutable version or a new validation attempt tied to the same unchanged artifact digest.

| Gate | Mandatory checks | Failure result |
|---|---|---|
| Upload/quarantine | Authentication, upload permission, scope assignment, size/type limits, digest, immutable storage | Reject or quarantine; never execute |
| Manifest validation | Strict schema, required fields, version compatibility, duplicate/unknown fields, dependency declaration | `rejected` |
| Static security validation | Unsafe code/content detection, forbidden capabilities, secret scanning, archive/path checks, dependency allowlist and provenance | `rejected` or security quarantine |
| Scope and permission validation | Effective RBAC principal, owner scope, least privilege, declared capabilities, resource allowlist | `rejected` |
| Isolated testing | Disposable sandbox, synthetic data, no production credentials/data, network denied by default, filesystem and CPU/memory/time limits | `testing_failed` / `rejected` |
| Acceptance | Component-specific functional, negative, boundary, regression, audit, and isolation tests | Remain non-operational |
| Independent approval | Authorized reviewer, separation of uploader and approver for privileged components, evidence digest review | Remain pending or reject |
| Activation | Re-verify digest, approval, scope, runtime compatibility, and all gate results | No activation on mismatch |

**No `BLOCKED` result counts as PASS.** All mandatory security and acceptance tests must pass. A missing environment, unavailable test, missing evidence, or inconclusive scan leaves the component non-operational.

Activation must be explicit and auditable. Approval alone is not activation. Activation must be reversible by disabling or revoking the exact version, without altering the source application or reopening legacy routes.

## 5. Runtime isolation and capability model

- Components are data/configuration, not trusted code.
- The runtime accepts only registered component types and versioned schemas.
- Logic evaluation must use a constrained interpreter or pre-reviewed execution engine with a fixed operation set; no arbitrary code evaluation.
- Tools invoke only pre-registered server-side adapters. Tool manifests may select an adapter and validated parameters, never arbitrary URLs, shell commands, SQL, filesystem paths, or code.
- Network egress is denied by default; any required destination must be explicitly allowlisted and constrained.
- Database access is mediated by application APIs with server-side RBAC checks. Components never receive raw database credentials or unrestricted SQL access.
- Each invocation receives a short-lived execution identity and the minimum declared capability set.
- Enforce timeouts, memory/CPU quotas, payload limits, concurrency limits, rate limits, and cancellation.
- Tenant components execute only within their persisted organization/location/department scope. No cross-tenant shared mutable state.
- A sandbox test must use synthetic isolated fixtures only. Production data, production credentials, and live external side effects are prohibited during validation.

## 6. RBAC and approval authority

All registry and component actions are subject to the canonical role model:

1. **Super Admin / Platform Admin:** one identity, one canonical security principal; platform-wide governance and explicitly authorized global components.
2. **Organization Admin:** manage components owned by the same organization within assigned permissions; cannot self-approve privileged changes where separation is required.
3. **Location Manager:** manage eligible components within the assigned location; cannot exceed organization or location scope.
4. **Client / Worker:** no registry-wide administration. Any component access is limited to explicitly approved read/use permissions within the assigned department.

For every action, reload the active user, role assignment, token version, and effective scope server-side. The component's stored owner scope must be resolved from the registry record and validated against the principal. Forged scope fields, guessed component IDs, stale sessions, disabled owners, or missing scope lineage must be denied and audited.

The Platform Admin login/session must resolve to the same canonical RBAC Super Admin identity. Do not create a second parallel administrative identity or trust a stale legacy Platform Admin cookie as authorization.

## 7. Append-only audit and evidence

The audit record must capture, as applicable:

- event ID, timestamp, request/correlation ID;
- actor RBAC user ID and effective role;
- resolved organization/location/department scope;
- component ID/version ID and artifact digest;
- action and lifecycle transition;
- decision (allow/deny) and stable reason code;
- validator/test/approval evidence references and evidence digests;
- approver identity and approval time;
- activation, disablement, revocation, and rollback details.

Audit history must be append-only at the database layer, protected from UPDATE/DELETE by the application principal, and independently integrity-checked. Never log secrets, raw credentials, full private file contents, or sensitive payloads. Missing or failed audit writes fail closed for privileged lifecycle transitions.

## 8. Versioning, rollback, revocation, and incident response

- Component versions are immutable; updates create new versions.
- Only one explicitly selected approved version may be active for a given scope and component slot, unless a documented multi-version policy says otherwise.
- Rollback means reactivating a previously approved and still-valid version after re-verifying its digest, dependencies, permissions, and current policy. It is not permission to bypass acceptance.
- A security incident, compromised uploader, revoked dependency, digest mismatch, or policy violation triggers immediate disable/revoke and audit.
- Revocation must stop new invocations and invalidate cached activation decisions. In-flight execution must be cancellable within the defined runtime limits.
- Preserve evidence and version history; do not delete rejected or revoked records to conceal prior actions.

## 9. Data migration and legacy resource adoption

This policy authorizes **no migration**. Uploading a component is not evidence of ownership of a legacy office, task, file, agent, approval, or other resource.

Any future data migration requires a distinct proposal and explicit approval containing:
- exact source and target snapshots and SHA-256 digests;
- exact source-to-target mapping evidence for every resource;
- persisted target RBAC ownership lineage;
- duplicate, orphan, conflict, and history treatment;
- idempotency and rollback/compensation plan;
- isolated dry-run and post-migration reconciliation evidence;
- independent security review and explicit human approval of the exact report digest.

Historical tenant snapshots and registry/RBAC snapshots are currently unavailable according to the approved inventory plan. Therefore historical row reconciliation and ownership matching remain suspended. Do not substitute ZIP archives, fixtures, or production databases for missing historical evidence. A schema-only inventory is not a migration authorization.

## 10. Required acceptance baseline for each component type

Each component version must have a test plan appropriate to its type. At minimum:

- schema and parser positive/negative tests;
- tampered digest and immutable-version tests;
- unauthorized uploader, approver, and activation tests;
- cross-organization, cross-location, and cross-department isolation tests;
- forged owner/scope, IDOR, stale session, disabled identity, and revoked-token tests;
- capability allowlist and forbidden-operation tests;
- dependency pinning/provenance and unavailable dependency tests;
- resource exhaustion, timeout, cancellation, and malformed-input tests;
- no-network/no-secret/no-production-data sandbox assertions;
- audit event presence and append-only UPDATE/DELETE denial;
- activation, disable, revoke, and rollback tests;
- regression tests proving all legacy operational routes remain denied.

A component is eligible for activation only when every mandatory test passes on the exact artifact digest and exact runtime version, all required CI jobs pass, no mandatory test is skipped or blocked, the security review is recorded, and an authorized approver signs the evidence digest.

## 11. Stage and release gates

- **Stage 3:** closed to direct source edits under this policy. The historical acceptance record still identifies Stage 3 resource migration as incomplete/open; this policy does not rewrite that test evidence or claim all ten legacy resource models are migrated. Work on new capabilities must use the governed component/configuration path where the existing runtime already supports it.
- **Stage 4:** remains closed. The Dynamic Component Registry policy does not open Stage 4, and no uploaded component can change this state.
- **Legacy operational routes:** permanently locked; no reopening, compatibility fallback, or route migration. Future functionality must use new RBAC-native interfaces with their own complete acceptance evidence.
- **Deployment:** no deployment or production activation is authorized by this document.

Any future proposal to change these gates requires a separate explicit governance decision and independent security review. A component upload, test pass, or administrator action cannot amend this policy.

## 12. Implementation status and next permitted work

This document specifies the target policy and architecture only. It does not claim that the DCR schema, upload interface, validation engine, sandbox runner, approval workflow, or activation service exists.

The next permitted work is a separately scoped design/specification for the registry's declarative manifest schema, database model, administrative API contract, and test plan. That design must remain documentation-only until the owner explicitly authorizes implementation under the source-change governance. No source code, database migration, route opening, data migration, Stage 3 reopening, Stage 4 reopening, or deployment is authorized here.
