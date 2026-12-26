# Mintora — Secrets and Environment Setup

## Files and rules

- `.env.example` is the committed template. It contains variable names and safe defaults/placeholders only.
- `.env` is the private local/server file. It must never be committed, uploaded to a public repository, or pasted into chat.
- On POSIX hosts, startup rejects a local `.env` whose permissions allow group/other access; restrict it to owner-only (`0600`). On Windows, use a host secret manager or restrictive NTFS ACLs because POSIX mode bits do not verify Windows ACLs.
- Production values should preferably be stored in the hosting provider's secret manager and injected as environment variables.
- Never store API keys, OAuth client secrets, refresh tokens, webhook secrets, encryption keys, or passwords in office logic JSON files.
- Do not use a real customer token balance as a test fixture.

## First-time setup

1. Copy `.env.example` to `.env`.
2. Generate a strong session secret locally:
   `python -c "import secrets; print(secrets.token_urlsafe(48))"`
3. Generate a password hash locally:
   `python -c "from werkzeug.security import generate_password_hash; print(generate_password_hash(input('Admin password: ')))"`
4. Generate a Fernet backup key locally:
   `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
5. Store each generated value in the private `.env` or host secret manager. Do not commit it.
6. Set `MINTORA_ENV=production` and `MINTORA_COOKIE_SECURE=true` only behind correctly configured HTTPS.

## Staging environment — isolated and mock-only

- Use the committed `.env.staging.example` as the staging template; the private runtime file remains `.env` and is ignored by Git.
- Staging requires its own session secret, admin password hash, and Fernet backup key. Generate these locally and never commit them.
- Every tenant database, platform-admin database, wallet/usage/rate-limit database, upload/output directory, backup, restore area, office configuration, local storage and compliance export path must resolve beneath `MINTORA_STAGING_ROOT`.
- The preflight rejects any staging path outside that root, path aliasing, symlinks, provider API keys, OAuth client secrets, WhatsApp tokens, payment secrets, or enabled external integrations.
- At runtime, `STAGING_MOCK_MODE` returns deterministic synthetic AI outputs, suppresses provider keys, and blocks Gmail/Drive/WhatsApp/payment/image integration routes. This lets offices be exercised without live provider calls or external side effects.
- Staging cookies are Secure and staging startup runs the preflight before Flask initializes any database. Serve a deployed staging instance only behind HTTPS.
- The GitHub Actions quality gate uses an ephemeral runner-only data root and explicitly disables external integrations, WhatsApp, Google Drive, payments and demo mode. It has no provider credentials and does not access production databases.
- The staging template is configuration only; it does not provision a public staging host. Hosting, DNS, TLS and a separate host secret manager must be configured by the operator before a network-accessible staging service exists.

## Integration status

| Integration | Configuration in template | Live status |
|---|---|---|
| Gemini / OpenAI / Anthropic | Provider key placeholders | Keys must be supplied and live E2E tested |
| Gmail | Google OAuth client and token encryption key | OAuth app and scopes must be configured and tested |
| Google Drive | Enable flag and folder ID | Reserved until Drive scopes and live consent/read/write are verified |
| Google Cloud Storage | Project, bucket and prefix | Adapter exists; server ADC/IAM and live access still need verification |
| WhatsApp Business | Phone/WABA IDs, access token, app secret, verify token | Reserved; webhook signature/replay protection and sandbox E2E remain |
| Payments | Provider-neutral sandbox/live keys and webhook secret | Reserved; select provider and complete sandbox E2E first |
| Backups | Encryption key, backup and staging paths | Backup utility exists; scheduler, offsite retention and full restore drill remain |

The template intentionally includes empty values for integrations that are not wired end-to-end. Presence of a variable does not mean the integration is implemented or active.

## Demo values

The `MINTORA_DEMO_*` values feed a read-only demo preview through `/api/wallet/demo` only when `MINTORA_ENV` is `development` or `test`, `MINTORA_DEMO_MODE=true`, and the authenticated session tenant exactly matches `MINTORA_DEMO_TENANT_ID`. The sidebar displays the balance/top-up/spent figures and only renders support channels that are explicitly configured. The endpoint logs a non-secret visibility diagnostic. This preview is not a wallet ledger: it does not accept top-ups, reserve/debit tokens, reconcile provider usage, refund, or integrate payments. Never enable it in production.

## Rotation and incident response

- Rotate a credential at its provider first, then update the private server secret.
- Restart/reload the relevant service after updating environment values.
- Revoke old OAuth grants/tokens where applicable.
- If a secret was committed or pasted into a public place, treat it as compromised and rotate it immediately.
- Do not print secret values in logs. Diagnostics may print only whether a required variable is present, never its value.
