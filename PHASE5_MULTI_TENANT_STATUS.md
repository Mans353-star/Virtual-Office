# MINTORA — Multi-Tenant Isolation Phase Status

**Branch:** `mintora-security-audit-hardening`  
**Verified commit:** `375305f31e9d3aae69e9fb8989428580d58cfb86`  
**Status:** Implementation and automated checks passed; not a production-release approval.

## Implemented

- Added a central tenant identity registry containing tenant metadata and user credentials only.
- Provisioned each customer with a separate SQLite database and a separate storage directory.
- Isolated office configuration, uploads, generated outputs, task records, logs, agent runs, feedback, learning records, AI reservations, and handoff/resource records through the tenant database and storage context.
- Preserved the existing legacy database as the legacy/super-admin workspace. Existing data was not copied into customer accounts.
- Added owner account provisioning for the legacy super-admin through `POST /api/admin/tenants`.
- Added email-based customer login, password hashing, account status checks, and immediate session rejection when a tenant is suspended.
- Bound background pipeline workers to the originating tenant database; keyed in-process running-task tracking by tenant database plus task ID.
- Added startup initialization and recovery for active tenant databases when running through `python app.py`.
- Added regression tests for separate tenant databases, overlapping task IDs, cross-tenant task lookup, customer denial of tenant provisioning, storage path confinement, password checks, suspension, uploaded-file isolation, and background worker context propagation.
- Updated the sign-in text to accept an email address or the legacy username.
- Added tenant runtime directories and registry files to `.gitignore`.
- Added `mintora_tenants.py` to Python compilation, Ruff, and Bandit workflow checks.

## Verification evidence

GitHub Actions quality run **#104** on the verified commit completed successfully:

- Python compilation: passed.
- HTML parser and inline JavaScript syntax checks: passed.
- Pytest: **66 passed**.
- Application integration self-tests (`python app.py --test`): passed.
- Ruff: passed.
- Bandit high-severity scan: passed.

These checks are automated repository tests. They are not a live-provider, production-deployment, external penetration, or data-restore certification.

## Remaining blockers before real customer onboarding

1. **Account lifecycle:** no customer self-registration, verified-email flow, password reset, MFA, invite flow, or customer-managed member/role administration. Accounts are currently provisioned by the legacy super-admin endpoint.
2. **Financial controls:** no customer billing ledger, invoices, payment reconciliation, or platform-wide aggregate provider-spend cap. AI reservations are isolated per tenant database, but a central cross-tenant spend ceiling and auditable charge ledger are not implemented.
3. **Data protection operations:** no verified encrypted backup/restore process per tenant, key rotation/KMS integration, retention/deletion workflow, or disaster-recovery exercise.
4. **Production runtime:** the current recovery path is tied to application startup via `python app.py`; WSGI/multi-worker deployment still needs an explicit recovery/lease/heartbeat design and shared-storage validation.
5. **Security hardening outside tenant boundaries:** SSRF defenses, malware scanning, WhatsApp webhook signature/replay protection, distributed rate limiting, TLS/reverse-proxy end-to-end verification, and independent penetration testing remain open.
6. **Legacy migration:** the old single-owner workspace remains separate. No migration or reassignment of historical customer/business data has been performed or validated.
7. **Live integrations:** no live AI provider E2E, WhatsApp E2E, payment-provider E2E, or mobile native build/device test is claimed.

## Change-safety record

- Changes were made only on `mintora-security-audit-hardening`.
- `main` was not modified.
- PR #1 remains Draft, open, and unmerged, with base `main`.
- No merge or deployment was performed.
