# MINTORA — Phase 6 Progress Review: Production Readiness and Integrations

**Branch:** `mintora-security-audit-hardening`  
**Latest code validation revision:** `c0340fea9d5629a15cc0b68e38c450c37c05f8b9`  
**Status:** CLOSED FOR LOCAL-FIRST DEVELOPMENT ONLY — NOT PRODUCTION-READY. Production, billing, and external-customer activation gates remain deferred. No merge, deployment, live customer onboarding, or production activation was performed.

## 1. Runtime topology and task recovery

### Implemented and verified
- `wsgi.py` is a production WSGI entry point and calls `initialize_runtime()`.
- Task execution uses an atomic SQLite lease claim, a worker ID, lease expiry, and a heartbeat thread.
- Separate worker processes cannot claim the same task concurrently in the regression test.
- Startup recovery preserves a task with a live lease and recovers stale/expired leases.
- Stale-task recovery releases only pending token reservations associated with the stale task.
- The runtime lease test suite covers atomic claims, ownership-only heartbeat/release, stale recovery, live-worker preservation, legacy working tasks, and separate processes.

### Still open
- Recovery currently changes a stale task to `status='new'` and `stage='failed'`, then tells the user to press Run again. It does **not** automatically enqueue/restart that task.
- `run_pipeline()` currently resets the task to `planning`, clears prior result fields, and starts the pipeline from the beginning. Automatically retrying a stale task without durable per-step checkpoints and provider-call idempotency could repeat already-submitted AI calls and create duplicate cost or outputs. Do not enable automatic retry until those safeguards exist.
- The task pipeline is still started from application code using a background thread. A WSGI worker restart can terminate that thread; a durable external worker/queue or a persistent dispatcher with tested idempotency is still required for unattended recovery.
- The process-level `RUNNING` set is not shared across workers; correctness relies on the SQLite lease. This is acceptable as a local optimization, not a distributed queue.
- Multi-process lease tests are not a substitute for a deployment-level test with the actual WSGI server, process count, filesystem, and SQLite locking behavior.
- Define and enforce the supported topology (single host, shared local tenant storage, worker count, and backup location) before enabling multiple production workers.

## 2. Tenant backups, restore, and deletion

### Implemented and verified
- `mintora_backup.py` creates SQLite online snapshots using `sqlite3.Connection.backup`, so the SQLite backup API handles the active database/WAL state.
- Backup files are encrypted with Fernet; backup and staging directories are restricted where the operating system permits.
- Backup metadata includes tenant identity and creation time; verification rejects a mismatched tenant identifier or wrong/tampered key.
- Restore writes to a new tenant-specific staging directory and does not overwrite the live database.
- Encrypted tenant asset archives now include `uploads/`, `outputs/`, and `offices_config.json`, with tenant identity, per-file manifest, path confinement, symlink/special-file rejection, an archive expansion limit, and Fernet authentication.
- Asset restores are extracted only to a new tenant-specific staging directory; they never overwrite live asset trees. CLI operations are available as `verify-assets` and `restore-assets-staging`.
- `backup --all` and `backup --tenant-id` now include the corresponding tenant assets; legacy backup includes legacy assets as well. Registry-only backups intentionally contain registry data only.
- The encrypted backup tool now also supports the central tenant registry: `backup --all` snapshots the registry first, enumerates tenants from that encrypted snapshot, then backs up those registered tenant databases. `backup --registry` is available for an explicit registry-only snapshot, and registry restore staging uses a `registry.sqlite3` filename.
- Tests cover WAL-aware snapshot consistency, isolated tenant restore, registry backup and staging restore, `backup --all` including the registry and registered tenants, wrong-key rejection, wrong-tenant rejection, and invalid tenant identifiers.
- `cryptography` is now declared in runtime requirements, installed in CI, included in compile/lint/security checks, and checked by environment preflight.
- Production preflight now requires a valid `MINTORA_BACKUP_ENCRYPTION_KEY`; development preflight warns if it is absent. `.env.example` documents key generation without including a real key.

### Still open
- No automatic backup schedule is installed.
- Asset archive/restore primitives and CLI commands are implemented. A new integrated synthetic restore-set test now restores registry, tenant database, wallet database, uploads, and outputs into isolated staging and verifies representative records and database integrity. A real-host drill that starts the application, authenticates a tenant user, and checks customer-visible records is still required.
- No automatic backup schedule is installed.
- No retention/rotation/cleanup policy or off-host copy is implemented.
- No key escrow, rotation, or recovery procedure has been verified.
- The integrated restore test remains synthetic and does not exercise a live service restart, application login, actual host paths, or production data-integrity comparison.
- No customer export/deletion workflow or deletion-verification evidence is complete.
- Asset retention/deletion and consistency between database records and restored upload/output files are also unverified.
- The backup command and staging restore are operator-run tools today, not unattended operations.

## 3. Financial safety and usage accounting

### Implemented and verified
- Per-tenant databases hold token reservations and resource usage.
- Reservations are created before provider submission and have explicit pending/submitted/charged/released transitions.
- Per-tenant limits exist for daily, task, agent, and call token reservations, plus media-byte limits.
- Pending reservations are released after a proven unsent/stale attempt; submitted attempts are not silently refunded.

### Still open — blocks billing
- This is a token reservation/usage control, not a financial ledger.
- There is no central cross-tenant provider-cost ledger or platform-wide provider spend ceiling.
- Provider-specific monetary pricing, exchange/price versioning, idempotent charge/refund, reconciliation, and immutable billing audit records are not complete.
- No payment provider integration or sandbox checkout/webhook/reconciliation E2E has been verified.
- Do not enable customer billing or live payment collection.

## 4. Security perimeter

### Implemented and verified
- Request hardening includes host allowlisting, origin checks for API mutations, bounded numeric route IDs, JSON size/type checks, security headers, and an atomic SQLite-backed write limiter shared by WSGI processes on the same host.
- Login-failure counters are also stored in the shared SQLite database, so restarting or switching WSGI workers does not reset the per-client-address lockout.
- Uploads are restricted to supported extensions and common file signatures are checked; DOCX ZIP structure is checked.
- Stored file paths are confined to the tenant's upload/output directories before download.
- Session cookies are HttpOnly and SameSite=Lax; Secure is enabled in production.
- Production requires a strong session secret.

### Still open
- The new limiter is shared across processes on one host only. It is not a multi-host/cluster limiter; a multi-host deployment needs a shared service such as Redis or another central store.
- Client identity currently uses `request.remote_addr`. Behind a reverse proxy, the proxy address may represent every visitor until a trusted-proxy configuration is implemented and verified. Do not trust arbitrary forwarded headers.
- Upload scanning is now wired into `/api/upload`; production rejects `off` and `optional` scan modes and fails closed if ClamAV is unavailable, errors, or detects malware. The actual production host still needs ClamAV installation/signature-update verification. The 500 MB upload ceiling, decompression-bomb handling, and hostile-document sandboxing still need a dedicated review.
- No WhatsApp webhook route/transport with signature, timestamp, and replay protection is present in the reviewed backend.
- TLS termination, trusted proxy count/headers, and production host configuration have not been verified against an actual deployment.
- The reviewed application code does not expose a general arbitrary-URL fetch/import endpoint; SSRF controls must be re-evaluated if such a feature or integration is introduced. This is not a claim that the entire attack surface has passed an independent SSRF audit.
- Phase-5 fine-grained RBAC and full IDOR/BOLA review across every tenant-owned endpoint remain open.
- No independent penetration test or full dependency/security audit has been completed.

## 5. Live integrations

- Current CI uses mocked provider responses for integration/self-tests; it does not prove live provider credentials, quotas, retries, billing attribution, or real network behavior.
- No live AI-provider E2E was completed in this review.
- WhatsApp integration and signed webhook E2E are not implemented/verified in the reviewed backend.
- Payment integration and sandbox E2E are not implemented/verified.
- Real credentials and customer data were not used.

## 6. Mobile application

- The supplied archive did not contain an authoritative Expo/React Native source tree.
- No replacement mobile app will be generated from the web frontend.
- Android/iOS builds and native SecureStore tests remain blocked until the actual mobile source and its authoritative revision are supplied.

## 7. Environment and imports

- `app.py` imports `mintora_env` before reading application configuration. That module loads the project `.env` file with `override=False`, so host/shell environment variables take precedence.
- `wsgi.py` imports `app` and then calls `initialize_runtime()`. The import is ordinary Python module loading; it is not a remote fetch.
- A previous CI failure was caused by the missing declared/install-time `cryptography` package while backup tests imported `cryptography.fernet`. The dependency is now explicit in `requirements.txt` and CI.
- `env_check.py` now validates the backup encryption dependency/key before startup; it never prints the secret value.

## 8. Latest CI evidence

- GitHub Actions run **#220** completed successfully on branch head `5d9a05f1df1200426bb1887966aa19faa0874d14` (workflow `Mintora V6 Quality Gate`, event `pull_request`).
- GitHub Actions run #229 completed successfully on commit `f2a99ddb63e1373f4563c5d3d9d12085e60268a4`; **89 pytest tests passed** in 20.80 seconds, including encrypted tenant asset backup and isolated restore tests. Ruff and Bandit passed.
- GitHub Actions run #236 completed successfully on commit `e424b120d0357c8c7b10a0c9d0744b68ce9086f5`; **89 pytest tests passed** in 19.12 seconds. HTML and both inline JavaScript checks, Python compilation, application integration self-tests, Ruff, and Bandit high-severity scan all passed. The CI integration self-test intentionally simulates provider quota/availability failures; it does not prove live provider access. Pandoc was unavailable on the runner, so PDF-to-Word conversion remains unverified.
- Python compilation, HTML parsing, both inline JavaScript syntax checks, application integration self-tests, Ruff, and Bandit high-severity scan all completed successfully.
- The self-test deliberately logged simulated provider quota/availability failures and fallback exhaustion. The optional PDF-to-Word path logged that Pandoc was unavailable; this does not establish a successful Pandoc conversion.
- GitHub Actions emitted deprecation warnings for Node 20-based GitHub Actions and Node's `punycode` / legacy `url.parse()` APIs. These did not fail run #220, but should be addressed in CI maintenance.
- Python compilation passed, including `mintora_backup.py`.
- HTML parsing and inline JavaScript syntax checks passed.
- Ruff passed.
- Bandit high-severity scan passed and now includes `mintora_backup.py`.
- Application integration self-tests completed and printed their success marker. Their logs include simulated provider quota/availability failures and fallback exhaustion; the optional PDF-to-Word path reports that Pandoc is not installed on the runner. The success marker does not prove live AI-provider calls or successful Pandoc conversion.
- CI success proves the checks above on GitHub Actions' Linux runner. It does not prove Windows/local-machine behavior, production hosting, live integrations, or production readiness.

## 9. Remaining work order

1. Build and test durable task dispatch/recovery so stale tasks can resume automatically without duplicate provider charges or duplicate outputs.
2. Add scheduled tenant backups, retention, off-host storage, key recovery/rotation, and a full end-to-end restore drill.
3. Add the central tenant-attributed financial ledger and global provider spend ceiling; keep billing disabled until reconciliation tests pass.
4. Complete proxy/TLS deployment verification, confirm ClamAV installation/signature updates on the host, and finish the full RBAC/IDOR/BOLA audit. The current limiter remains single-host only.
5. Implement and sandbox-test WhatsApp and payment integrations only when the required provider configuration and test accounts are available; run live AI-provider tests with non-customer credentials.
6. Obtain the authoritative mobile source before any mobile build work.

## 10. Local-first release target after Phase 6

GitHub Actions is a code/test gate; it is not the production host for this Flask backend. After the remaining gates are closed, prepare a local package with:
- the source and pinned dependencies;
- a validated local `.env` that is never committed;
- tenant registry, tenant databases, uploads, outputs, and backup paths outside public/static folders;
- a supported local process manager/worker topology;
- scheduled backup and log rotation;
- preflight, migration, smoke-test, backup/restore, and shutdown commands.

The final local runbook must be generated from the exact tested revision and the user's actual operating system. Do not treat a successful GitHub CI run as proof that the application is already running online.


## 11. External inputs and approvals required before production-readiness closure

The following items cannot be truthfully marked complete from repository CI alone:

- **Supported hosting topology:** confirm the initial target is a single Linux host with local persistent storage and one or more WSGI/worker processes, or provide the intended multi-host design. Multi-host operation is not supported by the current SQLite coordination/rate-limit implementation.
- **Trusted proxy and TLS:** provide the hosting/proxy type, canonical hostnames, trusted proxy count/header policy, and certificate/termination plan before configuring forwarded client identity or secure deployment settings.
- **AI live integration:** configure provider credentials as server-side secrets (never commit them), identify permitted provider/model accounts, and approve a hard test-spend ceiling in the provider billing account. Live tests must use non-customer test data.
- **Financial ceiling and ledger:** customer daily/monthly spending limits are optional and customer-defined; do not impose a mandatory customer quota by default. Usage must still be measured and charged against an available tenant balance. A separate platform emergency circuit breaker may stop provider spend to protect the service, but it is not a hidden customer quota and requires an owner-approved threshold before live billing. Provider/model price tables and effective dates must be verified before monetary charge calculation. No billing or paid usage should be enabled until idempotent reconciliation is tested.
- **WhatsApp:** choose the WhatsApp Business provider and supply a sandbox/test number, API credentials, webhook secret, and callback-capable test environment.
- **Payments:** choose the payment processor and supply sandbox credentials/webhook secrets; no live collection is permitted during tests.
- **Off-host backups:** choose a compliant object-storage destination such as Google Cloud Storage, S3, or R2 and provide a restricted service identity/credentials through the deployment secret manager. Do not use Google Drive API as the platform-backup destination; this is separate from customer-selected Drive files.
- **Mobile:** supply the authoritative Expo/React Native source repository/revision before native build work.
- **Independent security validation:** approve a defined penetration-test scope and provide an isolated test environment. CI scans are not a substitute.

The user has approved the architectural direction that a deliverable may be uploaded to the customer's cloud destination, but implementation must still use a separately scoped write grant and per-deliverable confirmation; the approval does not authorize broad or permanent access to customer cloud storage.

## Repository state

- Pull request #1 remains open and Draft, with base `main` and head `mintora-security-audit-hardening`; it is not merged.
- No deployment or live customer onboarding was performed. All code edits in this review were committed to the security branch only.

## Explicit non-claims

- Phase 6 production readiness is not complete; the local-first development baseline is closed under the explicitly accepted deferrals in Section 12.
- The system is not approved for production or billing.
- No merge, deployment, live customer onboarding, payment, or outbound messaging was performed.
- `main` was not modified.


## 12. Phase 6 disposition — local-first development closure

The platform owner confirmed the initial deployment target is **one Linux host with persistent local storage and SQLite**, with later expansion to multiple hosts when the budget and operational requirements allow it. The current SQLite lease and rate-limit design is single-host only; multi-host support is not claimed.

### Closure evidence
- GitHub Actions run **#242** completed successfully on code revision `c0340fea9d5629a15cc0b68e38c450c37c05f8b9`: 89 pytest tests passed; Python compilation, HTML parsing, both inline JavaScript syntax checks, application integration self-tests, Ruff, and Bandit high-severity scan passed.
- The latest media regression was fixed by trimming and concatenating matching audio/video intervals through FFmpeg's filter graph. The integration test now checks both stream durations and audio/video duration alignment; it no longer accepts a shortened video with a full-length audio stream.
- Tenant-scoped encrypted backup and isolated staging restore are covered by tests. An integrated synthetic restore-set test now verifies registry, tenant DB, wallet DB, uploads, and outputs together; this is not yet a real-host service restart/login drill.
- The WSGI entry point, SQLite task leases/heartbeat, multi-process atomic claim tests, and stale-task detection are present.

### Explicitly accepted deferrals — do not treat as production-ready

The owner has agreed that the following can remain deferred while Phase 7 is developed in a local/mock-first mode:

1. **Automatic task replay:** stale tasks are recovered to a safe failed/new state and require a manual Run action. Automatic restart is deferred until durable per-step checkpoints and provider-call idempotency exist. Phase 7 must implement its media queue as the first gated work item; do not turn on unattended media execution before its crash/restart and duplicate-job tests pass.
2. **Backup operations:** automated schedule, retention/rotation, compliant object-storage off-host backup adapter, key escrow/rotation/recovery, and a real-host registry + tenant DB + uploads + outputs restore drill with service restart/login remain release blockers. A synthetic integrated staging restore test is now present. Google Drive is selected for user-authorized file integration only; it is not approved as the platform-backup destination.
3. **Financial ledger and billing:** existing token reservations/usage records are not a complete monetary wallet/ledger. The owner does not want a mandatory daily cap imposed on customers; customers may choose optional limits. Before live paid usage, implement tenant-separated prepaid balances, provider/model price versions, idempotent charges/refunds/top-ups, reconciliation, and a documented platform emergency circuit breaker. The emergency circuit breaker is not a hidden customer quota. Billing and live top-ups remain disabled.
4. **Security perimeter:** trusted-proxy/TLS deployment verification, confirmation of production ClamAV installation/signature updates, full RBAC/IDOR/BOLA audit, and independent penetration testing remain open. Malware scanning is enforced in production code and fails closed if unavailable. External cloud URLs must not be enabled until the Phase 7 cloud adapter has strict SSRF/redirect/DNS-rebinding protections and tenant authorization tests.
5. **Live integrations:** real AI-provider credentials, WhatsApp Meta configuration and signed webhook tests, and payment-provider selection plus sandbox credentials are still absent. Use mocks only until those are supplied; do not claim live E2E.
6. **Mobile:** no authoritative Expo/React Native source tree was present in the supplied archive. Mobile builds remain deferred until the owner supplies the source repository and revision.
7. **Local/production operations:** final Linux host, domain, TLS termination, trusted proxy policy, service manager, backup destination credentials, and local-to-host restore rehearsal must be verified against the actual deployment environment before public launch.

### Phase boundary

This closure means the **Phase 6 local-development baseline** is accepted so the project can move to Phase 7 design/implementation in a gated, mocked, local-first mode. It does **not** mean that Phase 6 production readiness is complete, that the platform can run unattended without operator intervention, or that billing/cloud/WhatsApp/payment integrations are ready.

Phase 7 must begin with durable media-job dispatch, idempotency, resource reservation, and isolated FFmpeg execution. Real customer files, live provider spend, customer billing, external publication, and production deployment remain disabled until their corresponding gates pass.

## 13. Owner-confirmed decisions recorded for the next phase

- Initial host: one Linux server with persistent storage and SQLite; multi-host expansion later.
- Customer token limits: no mandatory daily cap by default; optional limits are customer-controlled. Usage must still be reserved and charged against available tenant balance before provider submission.
- Google Drive: selected for user-authorized customer-file integration only, using restricted per-file OAuth scopes. Platform off-site backup destination remains unselected and must use compliant object storage (Google Cloud Storage, S3, or R2), not the Drive API. The customer Drive identity and platform backup identity are separate.
- Provider keys: server-side environment variables/secret manager; never committed or exposed to the browser.
- Customer cloud read access and deliverable write-back are separate grants. Write-back remains per-deliverable and explicitly approved.
- WhatsApp: use the existing WhatsApp Business number once the Meta app, phone-number ID/access token, webhook verification token, signing secret, callback URL, and signature/replay checks are configured. The business number is available; the webhook secret and Meta app setup are not yet supplied.
- Payments: processor not selected. A sandbox is the provider's test environment for simulated payment success/failure/refund/webhook events without real collection; choose the processor and create sandbox credentials before implementation verification.
- Margin: configurable by provider/model/package. A 10% example may be used in tests only; no public price has been approved. Customer optional spend caps are not a substitute for prepaid-balance checks and accurate provider cost attribution.
