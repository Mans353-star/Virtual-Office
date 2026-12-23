# MINTORA — Phase 7 Strategic Architecture Scope

**Status:** SPECIFICATION RECORDED — NOT IMPLEMENTED  
**Prerequisite:** Phase 6 production-readiness blockers must be closed or explicitly accepted before Phase 7 implementation.  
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

These modules and schemas are **not present merely because they are listed here**. They must be implemented against the actual repository interfaces, with migrations and tests, in a later approved implementation pass.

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

## 13. Decisions still requiring confirmation before implementation

- Whether the cloud integration starts with Google Drive only or supports S3/R2 in the first release.
- Whether customers grant read-only access exclusively, or whether a separate approved write-back workflow is required for edited deliverables.
- Exact token allowances, monetary budgets, per-tenant limits, and platform-wide provider spend ceiling.
- Trial package definitions, price, and the meaning of first package activation.
- The approved list of references for each of the 14 offices.
- Which transcription provider/model is permitted and where audio may be processed.
- Temporary media retention duration, storage region, and deletion verification policy.
- Whether the expected first deployment is single-host or multi-host.


## 14. Confirmed deployment and commercial design decisions

The following decisions were confirmed by the platform owner for the first implementation target:

- **Initial runtime:** one Linux host with persistent local storage and SQLite. Keep interfaces and storage boundaries portable so a later multi-host migration is possible; do not claim multi-host support while SQLite is the coordination layer.
- **Cloud integration order:** Google Drive first. S3-compatible storage and Cloudflare R2 remain later adapters, not first-release requirements.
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
