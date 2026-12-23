# MINTORA — Phase 6 Initial Review: Production Readiness and Integrations

**Branch:** `mintora-security-audit-hardening`  
**Review basis:** Current repository and the supplied MINTORA master README/archive.  
**Status:** Phase 6 review started. No deployment, external service connection, customer data migration, or production activation was performed.

## Phase 6 goal

Prepare a verifiable release gate for production operations without weakening tenant isolation or exposing customer data. This phase is not a claim that the product is production-ready.

## Inventory confirmed from the available project materials

- The current active web/backend repository contains the Flask application, HTML interface, security helpers, tenant registry, and automated tests.
- The uploaded master README/archive documents the intended Expo/React Native mobile client, SecureStore abstraction, WhatsApp workflow, and multiple AI providers.
- The supplied archive explicitly reports that a complete mobile source tree was not present in the archive reviewed. No Android/iOS build can be claimed from those files.
- Existing phase-5 tenant isolation and basic account lifecycle controls have passed the latest repository CI run (70 pytest tests, integration self-tests, Ruff, Bandit, Python compilation, HTML/JS syntax checks).
- The current app startup recovery path is invoked through `python app.py`; this does not establish safe multi-worker WSGI recovery.
- AI provider, WhatsApp transport, and payment-provider live E2E evidence is not present.

## Phase 6 workstreams and acceptance criteria

### 1. Production runtime and task recovery — high priority
- Define supported deployment topology (single process vs WSGI/multiple workers).
- Introduce a durable lease/heartbeat and stale-worker recovery model before enabling multiple workers.
- Prove two workers cannot execute the same tenant task simultaneously.
- Prove recovery does not mark a live worker's task failed.
- Verify shared tenant storage and SQLite locking assumptions; otherwise document and enforce single-host/single-writer constraints.

### 2. Backups, restore, and deletion — high priority
- Implement consistent per-tenant SQLite backups using SQLite's backup API, including WAL-aware handling.
- Define encryption at rest and key management before backups leave the host.
- Add restore into an isolated staging path and verify tenant identity/data boundaries.
- Define retention, customer export, deletion, and deletion verification.
- Acceptance requires an actual restore drill, not merely a successful backup command.

### 3. Financial safety — high priority before charging customers
- Add a central, tenant-attributed usage/charge ledger.
- Enforce a platform-wide provider spend ceiling in addition to per-tenant reservations.
- Define idempotent charge/refund/reconciliation semantics and immutable audit evidence.
- Keep payment integration disabled until provider callbacks, signature checks, replay prevention, and reconciliation tests pass.

### 4. Security perimeter — high priority
- SSRF controls for every server-side URL fetch or import path.
- Malware/content scanning and stricter file handling for uploads.
- Distributed rate limiting or an explicitly enforced single-process limitation.
- WhatsApp webhook signature verification, timestamp/replay checks, and delivery callback validation.
- Verify TLS, trusted proxy configuration, secure cookies, and allowed hosts in the actual deployment topology.
- Complete RBAC/IDOR/BOLA review across every tenant-owned API route.
- Independent penetration test and dependency audit.

### 5. Live integrations — gated
- AI providers: live test timeouts, retries, fallback, usage attribution, and failure recovery using non-customer test credentials.
- WhatsApp: signed webhook E2E, customer approval state transitions, duplicate delivery, retries, and opt-out behavior.
- Payments: sandbox-only checkout/webhook/reconciliation tests before any live mode.
- No live credentials or real customer transactions should be used during early test runs.

### 6. Mobile application — blocked by source availability
- Obtain the actual Expo/React Native source tree and identify the authoritative branch/revision.
- Verify the Web storage adapter and native SecureStore adapter against the real source.
- Run TypeScript checks, Expo Web build, Android build, iOS build where available, and device-level auth/session tests.
- Do not create a substitute mobile app from the web interface.

## Easy items already closed in the preceding phase

- Super-admin tenant list and suspend/reactivate controls.
- Password reset by super-admin with global session revocation for the affected user.
- Customer self-service password change with current-password verification and mandatory reauthentication.
- Basic tenant team management with owner/admin/member boundaries and session revocation when a member is disabled.
- Regression coverage for these paths.

## First implementation order for Phase 6

1. Establish and test the actual deployment topology and single-/multi-worker constraints.
2. Add a safe per-tenant backup/restore utility and automated isolated restore tests.
3. Add a tenant-attributed central usage ledger and global spend ceiling before billing/payment work.
4. Close the remaining SSRF/upload/webhook/RBAC perimeter findings.
5. Run provider and WhatsApp sandbox E2E.
6. Resume mobile build work only after the authoritative mobile source is supplied.

## Explicit non-claims

- No production deployment has been made.
- No real customer onboarding, payment, or live outbound messaging has been enabled.
- No independent penetration test, backup restore drill, or live provider E2E has been completed.
- `main` remains untouched; all work remains on the security branch.
