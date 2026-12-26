# Office Logic Modules

Each office has a separate JSON file named `<office_id>.json`. Current files cover 14 customer-facing offices plus one platform-administration-only compliance office (15 total), and carry seven role profiles (manager, analyst, executor, monitor, research, reporter, communicator) plus office purpose, scope, boundaries, and approval policy.

## Runtime

`agent_profile_registry.py` loads the office files from this directory. The old root-level `agent_profiles.json` remains as a migration/backward-compatibility source; new office logic changes belong in this directory.

## Add or change an office

1. Copy an existing office JSON file and rename it to the stable new `office_id`.
2. Change `office_id`, `office_title`, office-level `logic`, and all seven profiles' office IDs/titles/domain focus.
3. Keep the seven role boundaries and handoff/output contracts explicit.
4. Validate the JSON and run the profile registry tests.
5. Have HR approve the office metadata and bind it to the approved office record before activating customer work.

## Supervisor final gate

Each office keeps its 7 specialist profiles (105 profiles across 15 offices: 98 for customer-facing offices and 7 for the internal compliance office). At runtime, a separate eighth `supervisor` agent role is provisioned for each office. It performs the mandatory final review after QA and office-manager review. This additional runtime role is intentionally separate from the 98 specialist profile registry, so the existing specialist files remain backward compatible.

## Scope limitation

These files currently isolate office-level policy and the seven agent role profiles/prompts. They do **not** yet extract each office's complete task-execution handlers, integrations, or data workflows from `app.py`. The HR binding selects a validated agent-profile set, not an arbitrary executable plugin. Full business-logic modularization remains open and must be done behind a stable interface with dedicated tests before it is called complete.

## Safety boundaries

- Office files are configuration/data, not executable Python. Do not load arbitrary Python modules or evaluate code supplied through the HR interface.
- Do not place API keys, passwords, OAuth tokens, private customer data, or billing data here.
- Office logic may describe a task and role policy; it cannot override platform security, tenant isolation, cost limits, or human approval gates.
- A newly added office currently receives a safe generic seven-role fallback if it has no dedicated profile. HR can select one of the validated office profiles when approving a new office. The active binding is stored inside that tenant's database with an incrementing version, approver identity, and timestamp. Every change is also appended to `office_logic_binding_history` and can be reviewed through `/api/offices/<office_id>/logic/history`. The authenticated HR/tenant-admin API supports reading or changing an existing office binding at `/api/offices/<office_id>/logic`. The agent router resolves the binding at runtime; an unbound dynamic office continues to use the safe generic fallback. Only validated profile IDs from this directory can be selected—no user-supplied Python or arbitrary file paths are loaded. The `platform_compliance` office and its profile are reserved to the platform `superadmin`; tenant owners, tenant admins and HR cannot list, bind, create, rename, delete or submit tasks to it.
