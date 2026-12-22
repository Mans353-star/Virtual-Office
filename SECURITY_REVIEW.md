# Security review and deployment acceptance checklist

## Implemented and source-verified
- Argon2id password hashing; signed time-limited bearer tokens; server-side active-user check on protected routes.
- Owner-scoped task detail, list, logs, report view and download; cross-user lookup returns 404.
- Mandatory explicit task consent persisted to `consents` and audit trail.
- Argon2id credentials; provider secrets loaded from server environment only.
- Fernet authenticated encryption of task title/description, agent output summaries, monitor feedback and report title/body.
- Parameterized SQL, bounded request body, field validation, UUID validation, secure report filename generation, security headers.
- Atomic SQLite task + reservation + idempotency record transaction.
- Per-process request throttles, DB indexes and bounded pagination.
- Untrusted task input clearly delimited in agent prompts with instruction-conflict warning.

## Not verified / not included as production guarantees
- SQLCipher / whole-file database encryption; Fernet is field-level only. Encrypt database volumes, backups and WAL at infrastructure level.
- Redis-backed shared rate limiting/cache, distributed task queue/lock, multi-instance correctness.
- TLS termination and certificate pinning; configure trusted reverse proxy and custom native pinning implementation.
- Device attestation, server-verifiable biometric step-up, root/jailbreak detection.
- FCM/APNs delivery, push token registration, SSE/WebSocket stream.
- Vendor-authoritative token counts/prices; current ledger stores estimates only.
- Password-reset email delivery and expiry flow; table exists but no reset endpoint is exposed.
- File upload endpoint and malware scanning; no upload surface is exposed.
- Full native binary viewers for every listed file subtype. The viewer component covers content sniffing and display branches; PDF/media require a valid URI and platform runtime validation.
- Live E2E with actual Anthropic/OpenAI/Gemini credentials.
- Native Android/iOS release build, Xcode/Gradle validation and battery/memory profiling.
- Git history scan: no `.git` directory was included in the supplied Phase 2 ZIP.

## Mandatory before public production
1. Run on encrypted hosts; use KMS-managed data keys and a documented rotation procedure.
2. Deploy behind HTTPS reverse proxy with HSTS and restrict direct access to Flask.
3. Move throttling and task execution to Redis + durable worker queue with distributed locks.
4. Add vendor usage extraction and verified price tables before displaying actual cost.
5. Add mail-backed password reset, session revocation, refresh-token lifecycle and account provisioning policy.
6. Complete native certificate pinning, app integrity checks and server-verifiable step-up auth.
7. Run dependency audit, mobile native builds, penetration testing and real provider E2E in CI.
