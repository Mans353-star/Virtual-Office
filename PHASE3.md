# MINTORA Phase 3 — final delivery candidate

## Scope preserved
This package starts from `MINTORA_Phase2_AI_Engine_Pipeline.zip`; it retains the original 14-office seed, 7 roles per office (98 agents), deterministic router with HR escalation, and Anthropic/OpenAI/Gemini provider adapters.

## Added in this delivery
- Argon2id password hashing and signed, expiring bearer tokens.
- Authenticated API routes; task reads, logs and reports are scoped to the authenticated owner (404 on cross-user access).
- Explicit consent gate for task submission; consent is persisted and audited.
- Request throttling, strict payload limits, security response headers and mandatory idempotency keys.
- Atomic SQLite transaction for task creation + estimated usage reservation + idempotency response.
- Fernet authenticated field encryption for task titles/descriptions and generated reports. Set a dedicated `MINTORA_DATA_KEY` and protect/rotate it using a KMS in production.
- Token/cost estimate endpoint and ledger. The current provider adapters do not normalize vendor usage metadata, so post-run counts are server-side estimates and `actual_cost_usd` remains NULL. They must not be represented as provider-billed actuals.
- Pagination and supporting indexes.
- Arabic-first Expo React Native app carried forward from the previous Phase 3 package.

## Bootstrap
1. `python -m venv .venv && source .venv/bin/activate` (Windows: `.venv\\Scripts\\activate`)
2. `pip install -r requirements.txt`
3. `cp .env.example .env`; set unique `SECRET_KEY` (32+ random chars), `MINTORA_DATA_KEY` (dedicated random key), `MINTORA_ADMIN_PASSWORD` (14+ chars), and provider keys.
4. `python run.py`

The first administrator is provisioned from `MINTORA_ADMIN_EMAIL` / `MINTORA_ADMIN_PASSWORD`. Authenticate at `POST /api/auth/login` using `email` and `password`. Never put provider keys in the mobile app.

## Required client flow
- Login, persist the bearer token using Expo SecureStore.
- Obtain explicit user consent using `POST /api/auth/consent` with `{"action":"submit_task","accepted":true}`.
- Call `POST /api/tasks/estimate` for the estimate.
- Submit `POST /api/tasks` with an `Idempotency-Key` header.
- Poll task detail and open/download the report using authenticated endpoints.

## Verification status
`python -m compileall -q mintora run.py tests` succeeds in the build environment. The unit test suite is included in `tests/test_phase3.py`, but could not execute here because Flask and the declared dependencies are not installed in the provided Python environment. No live provider end-to-end run was possible without real provider credentials. Android/iOS native builds, certificate pinning, FCM/APNs delivery and multi-instance distributed queue/lock were not run or claimed.

## Explicit production boundaries / security notes
- SQLite WAL plus Fernet field encryption is not full-database SQLCipher encryption. Use encrypted host volumes/backups and a managed key service; SQLCipher migration is still required if database-file-level encryption is a hard acceptance criterion.
- TLS must terminate at a trusted reverse proxy; bind Flask to loopback/private network only. The app does not claim certificate pinning or root/jailbreak detection.
- Biometric prompt on the mobile device is a local unlock only, not server proof of biometric identity. Sensitive server actions need a separately designed device-attestation / step-up-auth protocol.
- Rate limiting and `LOCK_RUN` are process-local. Use Redis-backed limiting and a durable distributed worker queue/lock for multi-instance deployment.
- Provider usage/cost is not exact until each adapter captures the vendor's authoritative usage fields and pricing catalogue.
- No FCM/APNs credentials or device registration were supplied; push delivery is not claimed.
- A native 10-format viewer requires native PDF/media/image packages and platform build verification; do not treat a WebView preview as equivalent to a fully isolated native viewer.
- Password reset delivery is not enabled because no verified email delivery provider is configured. The reset-token table is reserved for a future mail-backed flow; no reset URL is exposed.
- There was no Git repository in the supplied ZIP, so a Git-history secret scan/commit audit cannot be honestly reported. Scan the source repository and rotate any previously committed secrets before deployment.

## Evaluation Flywheel implementation (Phase 3)
See `PHASE3_IMPLEMENTATION_REPORT.md` for the implemented quality gate, configurable `min_score` thresholds, hallucination/critical-error rejection, root-cause records, encrypted institutional lessons, API endpoints, and verification limits.
