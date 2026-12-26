# Mintora — Secrets and Environment Setup

## Files and rules

- `.env.example` is the committed template. It contains variable names and safe defaults/placeholders only.
- `.env` is the private local/server file. It must never be committed, uploaded to a public repository, or pasted into chat.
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

## Integration status

| Integration | Configuration in template | Live status |
|---|---|---|
| Gemini / OpenAI / Anthropic | Provider key placeholders | Keys must be supplied and live E2E tested |
| Gmail | Google OAuth client and token encryption key | OAuth app and scopes must be configured and tested |
| Google Drive | Enable flag and folder ID | Reserved until Drive scopes and live consent/read/write are verified |
| Google Cloud Storage | Project, bucket and prefix | Adapter exists; server ADC/IAM and live access still need verification |
| WhatsApp Business | Phone/WABA IDs, access token, app secret, verify token | Reserved; webhook signature/replay protection and sandbox E2E remain |
| Payments | Provider-neutral sandbox/live keys and webhook secret | Reserved; select provider and complete sandbox E2E first |
| Backups | Encryption key, backup and staging paths | Encrypted backup utility and daily systemd timer templates exist; offsite retention and production restore drill remain |

The template intentionally includes empty values for integrations that are not wired end-to-end. Presence of a variable does not mean the integration is implemented or active.

## Demo values

The `MINTORA_DEMO_*` values feed a read-only demo preview through `/api/wallet/demo` only when `MINTORA_ENV` is `development` or `test`, `MINTORA_DEMO_MODE=true`, and the authenticated session tenant exactly matches `MINTORA_DEMO_TENANT_ID`. The sidebar displays the balance/top-up/spent figures and only renders support channels that are explicitly configured. The endpoint logs a non-secret visibility diagnostic. This preview is not a wallet ledger: it does not accept top-ups, reserve/debit tokens, reconcile provider usage, refund, or integrate payments. Never enable it in production.

## Reverse proxy and backup operations\n\n- `MINTORA_TRUSTED_PROXY_HOPS` defaults to `0`. Set it to `1` only behind the single trusted Nginx hop in `deploy/nginx-mintora.conf.example`, with the app bound to localhost and forwarded headers overwritten by Nginx.\n- Set `MINTORA_ALLOWED_HOSTS` to the exact production hostname. Never trust arbitrary forwarded headers or expose the WSGI port publicly.\n- The daily systemd backup timer is a deployment template, not proof it is installed or monitored. Off-site copies, retention, alerting, and a real restore drill remain operational requirements.\n- See `SECURITY_OPERATIONS_RUNBOOK_AR.md` for restore acceptance and non-destructive key rotation steps.\n\n## Rotation and incident response

- Rotate a credential at its provider first, then update the private server secret.
- Restart/reload the relevant service after updating environment values.
- Revoke old OAuth grants/tokens where applicable.
- If a secret was committed or pasted into a public place, treat it as compromised and rotate it immediately.
- Do not print secret values in logs. Diagnostics may print only whether a required variable is present, never its value.
