# MINTORA — Phase 7 Strategic Architecture Scope

**Status:** PARTIALLY IMPLEMENTED — LOCAL/TEST ONLY; NOT PRODUCTION READY  
**Prerequisite:** Phase 6 is closed for local-first development. Its production, billing, offsite-backup, live-integration, and independent-security gates remain open and must stay disabled until verified.  
**Working branch:** `mintora-security-audit-hardening`  
**Protected boundary:** Do not modify `main`, merge, deploy, or activate live customer services as part of this scope.

This document records the strategic requirements supplied for the next architecture phase. It is a target specification, not evidence that any feature below currently exists or works.

## 1. Product and architecture baseline

Retain the three-tier architecture:

1. **Presentation layer:** Responsive Arabic RTL SPA, shared design tokens, light/dark themes, periodic UI refresh, and confirmed WhatsApp intake.
2. **Orchestration layer:** Flask/Python backend, central Manager AI / AI Router, model fallback and cooldown, interrupted-task recovery, and prompt caching.
3. **Execution and data layer:** 14 specialist offices, with seven defined agent roles per office (98 role/office combinations), tenant-isolated SQLite data with migrations, and hybrid model providers.

Provider allocation in the supplied brief is a strategic target, not a verified current configuration:
- Gemini API: approximately 80–90%.
- Local Qwen 3: approximately 10–20%.
- DeepSeek-Coder V3: programming, security, and UI/UX work.
- Flux.1: media and editing workflows.

Actual model availability, licensing, provider names/versions, latency, token costs, and local hardware capacity must be verified before routing rules are enabled.

## 2. Four operating rules

### 2.1 Direct routing bypass for simple work
For a task classified as simple with routing confidence `>= 0.85`, route directly to only one or two suitable agents. Do not automatically invoke all seven agents for every task.

Acceptance evidence:
- Classification and confidence are persisted.
- Tests prove simple tasks use no more than two agents.
- Medium/complex tasks retain the required orchestration path.
- Low-confidence decisions fall back to the Manager AI.

### 2.2 Quality gate and evaluation flywheel
- Medium and complex tasks require a quality evaluation scored out of 100, a configurable `min_score`, root-cause analysis, and an approved institutional learning record.
- Simple tasks receive a lightweight check or a configurable random sample in the 10–20% range.
- Tenant-specific content must never leak into shared institutional lessons.
- A lesson must be reviewed/approved before becoming active guidance.

### 2.3 Seven-day trial
- The seven-day trial starts at the first actual package activation timestamp, `first_package_activation_at`.
- Trial activation must occur no later than 14 days after account creation.
- Record conversion velocity and the events used to calculate it.
- Enforce the trial and package limits server-side, not only in the browser.

### 2.4 Critical human approval gate
Pause and require explicit human approval before any financial, legal, security-sensitive, permanent deletion, external publication, permission escalation, or otherwise irreversible action. Record the approver, decision, scope, and timestamp. A model response alone is not approval.

## 3. Platform administration and isolated test tenants

### 3.1 Platform Super Admin
The platform owner account must be distinct from customer tenant accounts and customer owners:
- It manages tenant provisioning, suspension/reactivation, platform configuration, and permitted cross-tenant administration.
- It must not be represented as an ordinary customer tenant owner.
- Every privileged action must be audited.
- Use a separately configured credential and strong authentication; add MFA before public production use.
- Do not place credentials or password hashes in source control.

**Current-code observation:** the existing application already recognizes a configured legacy administrator as `tenant_id='legacy'` and `tenant_role='superadmin'`; tenant users authenticate through the tenant registry. This is a transitional implementation, not proof of a separate admin application, MFA, or a fully independent admin data plane.

### 3.2 Three demo tenants
Provide exactly three deterministic demo tenant identities in development/test environments only. Each must have:
- A separate tenant ID and isolated SQLite database.
- Separate uploads, outputs, and future cloud-asset namespace.
- Its own token/resource budget and usage history.
- Separate users/roles and test data.
- No shared session, file path, task record, usage ledger, or search result with another tenant.

Seed credentials must be generated for local testing or loaded from a protected test secret source. Never commit reusable demo passwords. Demo seeding must refuse to run when `MINTORA_ENV=production`.

Required tests:
- Log in independently to all three demo tenants and the platform Super Admin.
- Prove tenant A cannot read, mutate, download, search, or spend against tenant B/C resources.
- Prove each tenant's budget is enforced independently.
- Prove the Super Admin's privileged actions are explicit and audited.
- Use mock providers so isolation tests cannot create real provider spend.

## 4. Zero-storage client-cloud architecture

Target providers include Google Drive, S3-compatible storage, and Cloudflare R2.

- Keep original customer files in the customer's cloud account; do not store raw source media permanently on the Mintora application server.
- Accept provider file IDs or validated, authorized links. A pasted URL alone is not proof of permission.
- Prefer provider OAuth 2.0 with narrowly scoped, revocable access or short-lived signed URLs.
- Default access is read-only and limited to the selected object and task.
- Process only an isolated temporary working copy when required; delete it after completion or a bounded retention period, with cleanup evidence.
- Keep temporary media, derived outputs, and cloud credentials tenant-scoped.
- If a future workflow needs to write an edited output back to a customer's cloud, require a separate explicit write grant and human approval. Do not silently expand read-only permissions.

Security requirements:
- No permanent access tokens in plaintext or source control.
- Encrypt stored credentials and use a secret manager/environment injection for runtime secrets.
- Validate scheme, host, DNS resolution, redirects, and resolved IPs to prevent SSRF, including DNS rebinding and private/link-local/loopback targets.
- Do not pass user-controlled strings to a shell.
- Validate content type, file signature, extension, and file size.
- Record every external access in an audit log with tenant, task, office/agent, provider/object ID, scope, grant expiry, result, and timestamp.
- Permission changes and write grants require human approval.

## 5. Media pre-processing middleware

Before a video reaches the editing office or an agent:

1. Probe metadata using `ffprobe`: duration, dimensions, FPS, size, codec, and audio tracks.
2. Create a lightweight proxy (target 480p/720p, H.264, CRF 28–30), subject to media policy and resource limits.
3. Extract keyframes and scene-change references as WebP/JPEG.
4. Extract audio and produce a timestamped transcript where configured speech-to-text is available.
5. Build a compact `media_manifest.json` instead of sending raw media to the AI Router.
6. Run FFmpeg work asynchronously with durable job states: `queued`, `processing`, `ready`, `failed`.
7. Recover interrupted media jobs safely, with worker leases, checkpoints, idempotency, bounded retries, and cleanup.

The manifest should include:
- Stable media ID and tenant ID.
- Original provider/object reference (not a public unrestricted URL).
- Temporary proxy reference and expiry.
- Probe metadata.
- Keyframe/scene references.
- Transcript segments with timestamps.
- Suggested processing actions and processing status.

FFmpeg must be invoked with argument arrays (no shell), timeouts, resource limits, safe temporary paths, and validated input/output locations.

## 6. Office reference registry

Create a versioned `office_references.json` or equivalent registry for the 14 offices. Each office record should contain:
- Stable office ID/slug.
- Approved documentation URLs, repositories, and foundational libraries.
- Reference title, publisher/owner, version or revision, review date, and trust status.
- Scope and intended use.
- Optional source hash or pinned commit where applicable.

The AI Router should provide only the references relevant to the selected office and task. Agents must identify the references actually used in their output before quality approval. A proposed new reference must enter a review queue; it must not silently become trusted institutional guidance.

Examples named in the supplied brief (including `awesome-design-md`) are candidates to evaluate, not pre-approved trusted sources.

## 7. Unified SQLite FTS5 search index

Build a tenant- and office-scoped FTS5 index for:
- Media manifests and timestamped transcripts.
- Office reference registry entries.
- Approved prior task outputs.
- Approved institutional lessons and selected error records.

Requirements:
- Every indexed document has tenant ownership, office scope, source type, source ID, and lifecycle status.
- Search queries must enforce tenant and office permissions in the backend before returning snippets or IDs.
- Shared institutional records must be explicitly marked and reviewed; customer task content is private by default.
- Updates/deletions must synchronize with the source records.
- Tests must attempt cross-tenant and cross-office search, snippets, ranking, and direct-ID retrieval.
- FTS5 availability must be checked at startup; migrations and index rebuilds must be safe and repeatable.

## 8. Target Python modules and schemas

The supplied implementation targets are:
- `cloud_access.py`: provider grants, signed URL handling, SSRF validation, revocation, audit logging, and temporary-file cleanup.
- `media_proxy.py`: safe `ffprobe`/`ffmpeg` execution, proxy creation, keyframes, transcripts, and job-state handling.
- `search_index.py`: SQLite FTS5 schema, tenant/office-filtered indexing and querying, and index maintenance.

Required JSON Schemas:
- `media_manifest.json`
- `office_references.json`
- `access_grant.json`

The following modules and schemas now exist on the working branch and have unit/integration coverage. Their presence does not mean every provider, worker, or production workflow is connected:
- cloud_access.py: signed-URL validation with public-DNS checks and pinned HTTPS connections, explicit host/MIME allowlists, revocable scoped grants, write-grant approval IDs, audit records, and temporary-file cleanup.
- media_proxy.py: ffprobe validation, proxy generation, keyframe extraction, adaptive brightness/audio normalization, optional stabilization, render verification, and a SQLite leased/idempotent media job store.
- media_worker.py: single-host worker loop with leases/heartbeats, tenant-confined local-file resolver, manifest creation, and transcript/manifest indexing.
- google_drive_adapter.py: selected-file Google Drive API read adapter using a short-lived OAuth access token and an injected grant validator/token provider. OAuth consent, token vault/refresh, write-back, and offsite backup upload are not yet connected.
- search_index.py: tenant/office-filtered FTS5 indexing and search for task results, media manifests/transcripts, approved office references, and approved institutional lessons.
- office_reference_registry.py: 14-office registry loading, approved/candidate separation, prompt construction, and reference-use audit records.

Schemas and fixtures are present under schemas/, with tests for tenant scope, SSRF boundaries, malformed media, queue recovery, and search isolation.

## 9. AI Router integration

Integrate without a wholesale rewrite of the existing offices:
- Add policy/context adapters around the existing AI Router.
- Apply simple-task routing and medium/complex QA policy centrally.
- Supply only tenant-authorized media manifests and office references.
- Record model/provider, office, agents invoked, reference IDs, token usage, and quality outcome.
- Keep provider fallback/cooldown, but make reservations, submissions, retries, and charges idempotent.
- Cache only data whose tenant and sensitivity scope permit caching; never share private tenant prompts/results across customers.

## 10. Test and security acceptance

Target at least 80% meaningful test coverage for new modules and critical integration paths, with:
- Pytest for Python backend and security boundaries.
- Jest or equivalent only if a real JavaScript testable module layer exists.
- Ruff and Bandit for Python.
- ESLint for JavaScript if/when the frontend is organized to support it.
- SSRF, URL redirect, DNS rebinding, file-signature, path traversal, symlink, malformed media, oversized input, decompression/resource exhaustion, and cleanup tests.
- Multi-tenant IDOR/BOLA and cross-tenant search isolation tests.
- Worker crash/restart, lease expiry, duplicate dispatch, and idempotency tests.
- Mocked provider tests by default; sandbox/live provider tests kept separate and explicitly reported.

Coverage percentage alone is not a security certification. Independent penetration testing remains a separate release gate.

## 11. Explicit dependency on Phase 6

Do not start cloud/media automation until Phase 6 has a safe supported runtime topology and durable task dispatch/recovery. In particular:
- Automatic task retry must not restart a partially completed AI pipeline from the beginning without checkpoints and idempotency.
- Asset backup/restore and cleanup policies must account for temporary and generated media.
- Tenant-attributed usage records and a global provider spend ceiling must exist before expensive media jobs are enabled.
- SSRF, proxy trust, upload scanning, and authorization boundaries must be reviewed before accepting external media links.
- A multi-host worker topology must not be assumed while SQLite is the only shared coordination mechanism.

## 12. Completion criteria for this scope

Phase 7 is not complete until:
- Three demo tenants and the platform Super Admin pass independent login and isolation tests.
- Per-tenant budgets and a platform-wide spend ceiling are enforced before provider calls.
- Cloud grants are scoped, revocable, audited, and tested against SSRF.
- Original media remains in customer cloud storage; temporary working copies are cleaned up and verified.
- Media jobs are durable, restart-safe, and idempotent.
- Manifests are validated against schemas.
- Office references are versioned, reviewed, and actually injected into relevant agent contexts.
- FTS5 search is fast enough for the expected workload and passes tenant/office isolation tests.
- AI Router behavior passes routing, QA, human-approval, and fallback tests.
- Required security scans pass and no critical isolation issue remains open.

## 13. External decisions and operational inputs still open

The owner-confirmed architecture decisions are recorded in Section 14. The following still need external information or a later product decision before the corresponding live feature is enabled:

- Payment processor and merchant account selection, followed by sandbox credentials and verified webhook configuration.
- Approved model/provider accounts, model versions, pricing snapshots, and an owner-approved platform emergency spend circuit-breaker threshold. Customer daily/monthly caps remain optional and customer-controlled; prepaid balance checks are mandatory.
- The reviewed/approved reference set for each of the 14 offices; candidate references must remain untrusted until reviewed.
- Approved transcription provider/model, data-processing location, and consent/retention policy.
- Temporary media retention duration, storage region, deletion-verification policy, and off-host backup retention.
- Actual Linux host, domain, TLS termination, trusted-proxy policy, and service-manager configuration.
- WhatsApp Meta app, phone-number identity, access token, callback URL, verification token, and signing secret.
- Authoritative Expo/React Native source repository and revision before native builds.
- Independent penetration-test scope and isolated test environment.


## 14. Confirmed deployment and commercial design decisions

The following decisions were confirmed by the platform owner for the first implementation target:

- **Initial runtime:** one Linux host with persistent local storage and SQLite. Keep interfaces and storage boundaries portable so a later multi-host migration is possible; do not claim multi-host support while SQLite is the coordination layer.
- **Customer file integration:** Google Drive first, using the narrowest per-file OAuth scope such as `drive.file` and a picker/explicit file share. This is separate from platform backups.
- **Platform off-site backups:** Google Drive API policy lists backing up developer-app/project content to Drive as a prohibited use. Use a dedicated object-storage service such as Google Cloud Storage, S3, or R2 instead; provider selection remains open.
- **Customer cloud access:** read-only access to the specifically selected file by default, using a short-lived/revocable grant. Uploading a deliverable back to a customer's Drive is a separate write grant and requires confirmation for that deliverable.
- **Customer usage controls:** no platform-imposed daily token cap by default. Customers may set optional daily/monthly/task limits themselves. Before each provider call, the platform must reserve against that tenant's prepaid/available balance and record actual usage. A platform-wide emergency circuit breaker is an operator safety control, not a hidden per-customer usage cap; it must be separately documented and must not silently change customer package entitlements.
- **Commercial accounting:** maintain tenant-separated wallet/credit and usage ledgers, provider/model price versions, payment references, idempotent top-ups, charges, reversals/refunds, and reconciliation. Margin is configurable by product/provider/model; the example 10% margin is a test default only, not an approved public price.
- **Secrets:** provider credentials are injected server-side through environment variables or a secret manager. Never place credentials in source control, browser code, logs, or chat.
- **WhatsApp:** use the owner's existing Business number after the Meta app, phone-number identity, callback URL, access token, and webhook verification/signature configuration are supplied.
- **Payments:** provider selection remains open. Build against a provider adapter and sandbox first; do not enable live collection until the provider, merchant account, sandbox credentials, webhook verification, and reconciliation tests are approved.
- **Mobile:** no mobile implementation/build until the authoritative Expo/React Native source and revision are supplied.

## 15. Automatic FFmpeg enhancement and final-video QA gate

Every video deliverable produced by the editing office must pass through a post-render FFmpeg enhancement and validation pipeline before it can be marked ready for customer approval. This applies to **video deliverables**, not documents or unrelated file types.

### Processing stages

1. **Probe and baseline:** use ffprobe to record duration, frame size, frame rate, pixel format, video/audio codecs, audio stream count, and stream durations.
2. **Analyze before enhancing:** detect orientation/aspect ratio, exposure and contrast problems, color cast, noise, shake/jitter, frame-rate characteristics, clipping, black frames, silence, and audio/video offset where measurable.
3. **Adaptive technical correction:** select only relevant, bounded corrections:
   - motion: stabilization when shake is detected; optional frame interpolation/smoothing only when the source and compute budget justify it;
   - lighting/color: bounded exposure, brightness, contrast, white balance/color correction, and highlight/shadow recovery;
   - image clarity: conservative denoise and sharpening when analysis indicates a need;
   - visual finish: approved transitions, fades, and effects requested by the task.
4. **Render:** run FFmpeg asynchronously with argument arrays (never shell=True), isolated temporary paths, strict timeouts, CPU/memory/duration limits, bounded retries, and idempotent job identifiers. Preserve the original source and render to a new output.
5. **Post-render verification:** run ffprobe again and validate playable container/streams, expected dimensions/aspect ratio, frame rate, duration, audio/video synchronization, audio loudness/clipping, and the requested edits. Run black-frame/freeze/silence checks where applicable.
6. **QA decision:** only a passing render is marked ready. If an enhancement makes quality worse, fails validation, or exceeds resource limits, retain the original and either retry with a safer profile or mark the deliverable failed with a clear report. Do not silently publish a degraded result.
7. **Audit and cost attribution:** record the selected enhancement profile, exact filters/settings, input/output hashes, FFmpeg version, probe results, QA findings, worker/job ID, tenant, task, office, and measured resource usage.

### Safety and quality constraints

- Do not apply the same aggressive filter chain blindly to every video. The requirement is that every video receives the analysis and QA pipeline; actual enhancement filters are selected adaptively.
- Do not upscale, oversharpen, over-saturate, denoise away important detail, or interpolate frames by default when source quality or resource cost makes that harmful.
- Keep stylized or content-changing effects limited to the task request or an explicitly approved preset. The critical human approval gate still applies to external publication and irreversible actions.
- Temporary proxies and intermediate renders are tenant-scoped and removed after the configured retention period; cleanup is verified and audited.
- Tests must cover multiple codecs, portrait/landscape sources, missing audio, variable frame rate, offset audio, silent sections, malformed media, oversized duration/resolution, interrupted renders, duplicate jobs, cleanup after success/failure, and QA rejection of corrupted or out-of-sync output.
- The media QA gate must include a regression test proving both video and audio segments are trimmed and concatenated consistently when silence removal is requested. Checking only the container duration or video stream is insufficient.

## 16. Phase 7 implementation sequencing

1. Establish tenant-safe media job records, durable single-host dispatch/leases, idempotency, and resource reservations before enabling FFmpeg jobs.
2. Implement and test tenant cloud grant validation and SSRF protections before enabling external file retrieval. Google Drive OAuth/file-ID access is the first provider adapter.
3. Implement media_proxy.py and the adaptive FFmpeg enhancement/QA pipeline; validate synchronization and cleanup under worker interruption.
4. Implement media_manifest schema validation and the tenant/office-scoped FTS5 index.
5. Implement and validate the office reference registry and AI Router context adapter.
6. Add commercial wallet/usage ledger and payment-provider sandbox adapter before enabling paid customer usage or top-ups.
7. Add WhatsApp sandbox/webhook integration after Meta configuration is available.
8. Keep mobile builds and independent penetration testing as external release gates until the required source and test scope are supplied.

A feature may be developed with deterministic fixtures and mocked cloud/provider services, but it must remain disabled for real customer data or live billing until its external credentials and release gates are verified.

## 17. Implementation progress and remaining gates (2026-12-24)

### Implemented on the working branch

- **Dynamic agent routing:** the Manager planning response now carries routing_confidence. A simple/low task with confidence >= 0.85 uses the Manager/router plus one executor; a deterministic 15% task-ID sample also invokes the monitor for light QA. Other tasks retain the full multi-agent path.
- **Scored QA:** medium/complex tasks use a 100-point rubric (accuracy 25, completeness 25, constraints 20, clarity 15, security/data safety 15), with configurable min_score, revision attempts, and root-cause capture. File deliverables are blocked unless both QA and manager approval pass.
- **FFmpeg final pass:** every edited video deliverable from the editing office is passed through a final FFmpeg enhancement/verification step before saving. It measures average luminance and applies bounded brightness/contrast correction, normalizes audio loudness when audio exists, and currently applies the conservative deshake filter whenever that FFmpeg filter is available. Requested visual effects remain task/preset driven. Automatic shake detection, deeper color/noise analysis, and adaptive selection of motion effects are still open; do not describe the current implementation as detecting shake before stabilization.
- **Media queue/API:** POST /api/media/jobs and GET /api/media/jobs/<job_id> provide tenant-scoped local-file job enqueue/status. The standalone media_worker CLI processes queued jobs. The HTTP enqueue route intentionally rejects arbitrary URLs and non-local providers until cloud grants and a provider resolver are connected.
- **Google Drive read adapter:** a file-ID-based read adapter exists and accepts an injected token provider and grant validator. It does not implement the OAuth consent callback, encrypted refresh-token vault, or Google Drive upload/write API.
- **Search:** /api/search queries the current tenant database and exact office scope. The AI pipeline indexes approved office references before retrieval, approved task results after publication, and institutional lessons when present. Media worker indexes manifest metadata and supplied transcript segments.
- **References:** the registry has 14 office entries. Official Python/Flask/pytest/FFmpeg/OWASP sources are approved where reviewed; other office-specific entries, including awesome-design-md, remain candidates and are explicitly marked unapproved in agent prompts. Candidate references cannot be recorded as approved usage.
- **Cloud primitives:** read grants are scoped to tenant/task/office/agent/object and expire/revoke; write grants require an approval ID. Signed URL retrieval requires explicit host and MIME allowlists and pins DNS-resolved public addresses. The Google Drive adapter is read-only.
- **Demo tenants:** seed_demo_tenants.py creates exactly three named demo tenants only when MINTORA_ENV is development/test and MINTORA_ALLOW_DEMO_TENANTS=1. It generates one-time passwords, stores only hashes, is idempotent, and rolls back a tenant if its DB initialization fails. The script has not been run; no demo accounts have been created by this change.

### Verified CI history and current verification

- GitHub Actions run #414 verified the direct-routing bypass and scored-QA path: 142 pytest tests passed; aggregate coverage remained above 89%; HTML/JavaScript checks, Python compilation, application integration self-tests, Ruff, and Bandit passed.
- GitHub Actions run #422 verified the initial critical-approval backend and Google Drive read adapter: 145 pytest tests passed; aggregate coverage was 90.17%; google_drive_adapter.py was 90% and media_worker.py was 84%.
- Run #439 failed on one test-fixture issue in the critical-QA retry test (the test supplied one monitor result while the retry loop correctly requested three). The fixture was corrected; no production-code failure was identified by that assertion.
- Run #449 passed pytest and application integration self-tests but failed Ruff on E731 in a test-only lambda; that lint issue was corrected.
- Run #470 completed successfully: 154 pytest tests passed; aggregate coverage 87.51%; google_drive_adapter.py 90%, media_worker.py 84%, mintora_tenants.py 80%, and seed_demo_tenants.py 80%; Python compilation, application integration self-tests, Ruff, and Bandit passed.
- Run #484 completed successfully: 155 pytest tests passed; aggregate coverage 87.45%; cloud_access.py 87%, media_proxy.py 90%, search_index.py 98%, google_drive_adapter.py 90%, media_worker.py 84%, mintora_tenants.py 80%, and seed_demo_tenants.py 80%. HTML/JavaScript checks, compilation, application integration self-tests, Ruff, and Bandit passed. The run included seed_demo_tenants.py in the Bandit command. A duplicate compile target was removed from the workflow afterward; the next CI run must verify the cleaned workflow revision.

Do not treat an earlier successful run as proof of commits added after it.

### Still not implemented or not live-verified

1. **Google Drive account setup:** OAuth consent flow, Google Picker/file selection, encrypted per-tenant refresh-token storage, token refresh/revocation, and live sandbox verification.
2. **Cloud write and backup:** Drive upload/write-back, the separate owner backup Drive integration, scheduled offsite backups, retention, key recovery/rotation, and full restore drill. The write-grant primitive is not an upload implementation.
3. **External media worker:** the media API currently accepts local tenant files only. Google Drive resolver injection is available as a seam but is not wired to the HTTP route or a running service. No systemd worker service is installed.
4. **Transcription:** the manifest supports timestamped transcript segments and the index can search them, but no speech-to-text provider is connected; current worker accepts transcript data supplied by its resolver.
5. **Media QA depth:** stream presence, duration, sync, and output integrity checks exist. Automated black-frame/freeze detection, clipping/loudness acceptance thresholds, noise/color-cast analysis, and adaptive effect selection need more tests and stricter policy.
6. **Reference coverage:** candidate references exist for the 14 offices, but most have not been independently reviewed/approved. The AI records reference IDs when supplied; mandatory QA rejection when a medium/complex task omits approved references still needs enforcement.
7. **Search coverage:** task results, media manifests/transcripts, office references, and institutional lessons are indexed. Approved error records and index deletion/rebuild synchronization still need implementation and tests.
8. **Critical human gate:** backend detection now honors the Manager's requires_human_approval flag and catches selected high-risk action phrases. It records pending approvals only after QA and manager review pass, blocks deliverables while pending, and exposes owner/superadmin GET/POST decision endpoints with an audit trail. After approval, local deliverables can be generated from the stored task result. A front-end approval UI and actual external action executor/publication integration are still missing.
9. **Trial and conversion:** the tenant registry now has first_package_activation_at, trial_expires_at, trial_status, first_paid_at, and conversion_velocity_seconds. Backend helpers enforce a seven-day trial beginning at first package activation, reject activation after 14 days from tenant creation, make activation idempotent, and record first-paid conversion velocity. Package-activation UI/API and real payment-webhook integration are still not connected.
10. **Financial and live integrations:** tenant wallet/usage ledger, price-versioned provider costs, payment sandbox, WhatsApp sandbox/signature verification, and real provider spend controls remain Phase 6/external gates.
11. **Demo tenants and admin separation:** the guarded three-tenant seed script exists but has not been executed; independent admin application/data plane, dedicated admin identity lifecycle, and MFA still require implementation/acceptance tests.
12. **Provider/model reality:** Gemini/Qwen/DeepSeek/Flux allocations, model availability, prompt caching, provider fallback/cooldown, and actual hardware capacity must be validated against configured providers and secrets.
13. **98-agent specialization:** the current implementation has seven role prompts reused with office-specific context across the 14 offices. It does not yet provide 98 independently versioned per-office agent profiles with a formal non-overlap/conflict matrix and acceptance tests.

### Release decision

Phase 7 is **not complete**. The local implementation foundation is in place, but Google Drive live OAuth and customer write-back, object-storage off-site backup, external media processing, transcription, front-end critical-approval workflow, trial/package integration, billing, and the remaining search/reference QA gates are still open. Continue only on mintora-security-audit-hardening; do not merge, deploy, touch main, or enable live customer data/billing without explicit authorization and the required verification evidence.


## 18. Gmail account isolation and private switching (2026-12-24)

The owner-approved privacy requirement is stricter than a tenant-wide connected-account list:

- Gmail connections are stored inside the tenant database, not in a global cross-tenant account directory.
- A connection is private to its connecting owner by default.
- A private connection is never included in another user's list response, account counts, or switch options.
- Switching the active account is session-scoped and rechecks the caller's access on the server.
- A connection may be changed to shared by its owner, but sharing alone does not expose it: each additional user must receive an explicit per-connection grant.
- Returning a connection to private mode immediately removes it from other users' visibility, even if old grant rows remain.
- Revocation removes grants and invalidates any active session selection at its next authorization check.
- Visibility changes, grants, revocations, and switches are audited.
- Only the connection owner can change visibility, grant/revoke another user's access, or revoke the connection.
- Gmail account identifiers are not accepted from client-side storage as proof of access; every backend operation must revalidate tenant-local ACLs.

### Implementation added on the working branch

- `gmail_account_access.py` adds tenant-local connection metadata, explicit per-user access grants, private/shared visibility, session account switching, revocation, and audit events. It accepts only encrypted refresh-token bytes from a future OAuth adapter; it does not accept or persist plaintext tokens.
- `app.py` exposes authenticated APIs for listing visible accounts, switching, changing visibility, managing explicit user grants, and disconnecting an owned account.
- `index.html` adds a Settings panel that lists only server-authorized accounts and offers switch/private/shared controls.
- `tests/test_gmail_account_access.py` covers private-by-default behavior, explicit grants, private-mode hiding, owner-only changes, account switching, revocation, and plaintext-token rejection.
- CI now compiles, tests, lints, and security-scans the Gmail privacy module.

### Remaining Gmail integration gates

- Google OAuth start/callback with session-bound state and PKCE, verified Google identity lookup, Gmail read/send scope request, and Fernet refresh-token encryption helpers are implemented. Actual Google consent-screen verification, token refresh/revocation orchestration, encrypted token key rotation/recovery, Gmail message/thread listing, draft/reply/send APIs, and live Google verification remain open.
- The UI deliberately does not fabricate connected accounts or claim Gmail is live. The privacy layer is ready for an OAuth adapter, but no account can be connected until that adapter is implemented and Google credentials/consent are supplied.
- The active account selection is scoped to the current authenticated session. It is not a shared "last selected account" setting across all users.
- Owner privacy is enforced server-side, not by merely hiding an item in the browser.

This work does not authorize merge, deployment, or production Gmail access.


## 19. Local-first storage and future Google Cloud Storage adapter (2026-12-24)

- The default remains local tenant storage on the single Linux host. No GCS bucket is required or contacted in local-first mode.
- `storage_backend.py` now defines a storage backend contract, a tenant-prefixed local implementation, and an optional Google Cloud Storage implementation.
- GCS uses Application Default Credentials supplied by the server environment/workload identity. Service-account JSON keys must not be committed or placed in browser configuration.
- Object names are confined under `<prefix>/tenants/<tenant_id>/...`; tenant identifiers and object keys are validated, and signed URLs are limited to GET/PUT with a bounded 30–3600 second lifetime.
- The adapter is not yet wired as the active application storage provider, and no bucket/IAM configuration or live GCS upload/restore test has been performed. This is intentional: the current hosting decision remains local Linux storage.
- `.env.example` documents the future GCS project/bucket/prefix and backend selection variables without supplying credentials.
- Before activation, create a dedicated bucket and workload identity with least-privilege object permissions, enable uniform bucket-level access and public-access prevention, define lifecycle/retention and versioning, and test cross-tenant denial and restore. Do not grant broad project-owner credentials to the app.

The Gmail account privacy implementation is separate from Google Cloud storage credentials. Gmail OAuth credentials and refresh-token encryption keys must be separately managed and must never be reused as GCS credentials.


## 20. Gmail OAuth implementation boundary (2026-12-24)

- `gmail_oauth.py` now builds Google Authorization Code + PKCE URLs, exchanges one-time authorization codes, refreshes access tokens, verifies the returned Google identity/email, and encrypts/decrypts refresh tokens with a dedicated Fernet key.
- `app.py` adds a session-bound OAuth start and callback. State and PKCE verifier are stored in the authenticated session, state is single-use, identity email must be verified, and refresh tokens are encrypted before tenant-local persistence.
- `index.html` includes a Gmail connect control in Settings. The connect action is unavailable until server-side OAuth client ID, client secret, redirect URI, and token-encryption key are configured.
- Requested Gmail scopes are `gmail.readonly` and `gmail.send` plus OpenID/email identity scopes. The app must complete Google's OAuth consent-screen configuration and any verification/security assessment required for restricted Gmail scopes before real customer onboarding.
- The callback rejects a response without a refresh token rather than storing an access token as a substitute. Existing-account refresh-token reuse/re-consent recovery is not yet implemented.
- No Gmail inbox/thread read, AI reply draft, quick-reply send, or mail synchronization endpoint is yet wired. The privacy and OAuth foundations must not be described as a finished Gmail integration.
- No real OAuth client credentials, user mailbox, or live Google API calls were used in CI.


## 21. Gmail inbox and explicit reply workflow (2026-12-24)

- `gmail_api.py` implements bounded inbox listing, metadata-only list reads, full message reads, and MIME-safe threaded replies.
- Authenticated application routes operate only on the session's active Gmail connection. Each request revalidates the tenant-local user ACL before decrypting the stored refresh token and obtaining a short-lived access token.
- The inbox page is separate from Settings. Account switching is done in Settings and is scoped to the current user session.
- The owner can maintain a per-connection quick-reply allowlist. A quick reply is rejected unless the recipient is on that list. A recipient not on the list is not blocked from manual reply; manual send is allowed after a separate explicit confirmation.
- Both quick and manual sends require an explicit confirmation flag in the API and a browser confirmation prompt. Send events are audited without storing message bodies.
- Inbox list operations request message metadata first; the full body is retrieved only when a user opens a message.
- No real Gmail account was connected in CI. Google OAuth consent-screen review, restricted-scope verification, token refresh against Google, message read, and actual send/reply sandbox verification remain external/live acceptance gates.


## 22. Approved-reference QA enforcement (2026-12-24)

- `office_reference_registry.evaluate_reference_gate` evaluates reference-use audit rows for each task.
- Medium/complex tasks fail closed when the office has approved references but none of the analyst/research/executor/monitor/reporter roles records at least one approved reference actually used.
- Any unapproved/candidate reference claim by those roles fails the reference gate.
- Simple tasks bypass this mandatory reference gate, consistent with the lightweight QA rule.
- Offices with no approved references configured are not falsely reported as having passed a source review; the gate is marked not required until approved sources are reviewed and added.
- `app.py` now incorporates the reference gate into final task approval and deliverable eligibility, and records a task-log event on failure.


## 23. Explicit 98-agent profile registry (2026-12-24)

- `agent_profiles.json` defines exactly 14 office IDs × 7 roles = 98 profiles.
- `agent_profile_registry.py` validates the exact count, unique office/role pairs, required responsibility/boundary/handoff/output fields, and complete role coverage for every office.
- `app.py:agent_system` now injects the profile for the exact office and role into each agent system prompt. Missing or invalid profile data fails the task setup rather than silently falling back to a generic agent.
- Each profile explicitly states exclusive responsibility, scope, boundaries, handoff contract, and output contract. This is the first enforceable separation layer; it does not imply 98 concurrently running processes or independent model instances.
- The registry is included in CI compilation, coverage, lint, and security checks.
