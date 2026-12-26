# Mintora owner authentication — setup guide

The Phase 1 branch now authenticates the owner in Flask. The browser no longer decides whether a password is correct.

## Required environment variables

- `MINTORA_ADMIN_USERNAME`: owner login name (defaults to `admin`).
- `MINTORA_ADMIN_PASSWORD_HASH`: Werkzeug password hash. Never put the plain password in this variable or in source code.
- `MINTORA_SESSION_SECRET`: long random secret used to sign session cookies. Use a different value per deployment.
- `MINTORA_ENV`: set to `production` only behind HTTPS. Production startup refuses to run without a session secret of at least 32 characters.
- `MINTORA_COOKIE_SECURE`: optional. Set to `1` when serving over HTTPS. Do not set it for plain HTTP localhost testing.

## AI token and media budgets

Every provider attempt is pre-reserved in SQLite before the provider or its file-upload API is called. The reservation charges a conservative input estimate (UTF-8 prompt bytes) plus the configured maximum output tokens; failed provider attempts are not refunded because the provider may already have incurred usage. Configurable UTC-day limits are:

- `MINTORA_TOKEN_DAILY_LIMIT` (default `500000`): total reserved tokens per day.
- `MINTORA_TOKEN_TASK_LIMIT` (default `150000`): reserved tokens per task per day.
- `MINTORA_TOKEN_AGENT_LIMIT` (default `50000`): reserved tokens per agent role within a task per day.
- `MINTORA_TOKEN_CALL_LIMIT` (default `75000`): maximum estimated input plus output tokens for one provider attempt.
- `MINTORA_TOKEN_MAX_OUTPUT` (default `2000`): hard output-token cap sent to supported providers.
- `MINTORA_MEDIA_DAILY_BYTES_LIMIT` (default `100000000`), `MINTORA_MEDIA_TASK_BYTES_LIMIT` (default `25000000`), `MINTORA_MEDIA_AGENT_BYTES_LIMIT` (default `20000000`), and `MINTORA_MEDIA_CALL_BYTES_LIMIT` (default `20000000`): limits for binary media bytes submitted to AI providers.

Set any limit to `0` to disable the corresponding usage. Invalid settings or a database error fail closed before the provider call. If tokens or media capacity are insufficient, API calls return HTTP 402 with code `insufficient_tokens`; the task log records reservation decisions. Prompt token estimates are intentionally conservative and provider tokenizer usage is not reported as exact accounting. These limits constrain this application's provider requests, not provider-side account spending outside Mintora.

## Generate the values locally (PowerShell)

Run these commands in the same terminal that will start Mintora:

```powershell
python -c "from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass('Choose admin password: ')))"
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Copy the first output into `MINTORA_ADMIN_PASSWORD_HASH` and the second into `MINTORA_SESSION_SECRET`. Do not send either value in chat and do not commit them.

Example local environment setup (replace the placeholder values in your own terminal):

```powershell
$env:MINTORA_ADMIN_USERNAME = "admin"
$env:MINTORA_ADMIN_PASSWORD_HASH = "<paste the generated password hash>"
$env:MINTORA_SESSION_SECRET = "<paste the generated random secret>"
$env:MINTORA_ENV = "development"
$env:MINTORA_COOKIE_SECURE = "0"
python app.py
```

For a production deployment, set `MINTORA_ENV=production`, terminate HTTPS at a trusted reverse proxy, and keep `MINTORA_COOKIE_SECURE=1`. Never expose the development server directly to the internet.

## Security behavior

- All `/api/*` routes are denied unless an authenticated owner session exists, except the login and session-status endpoints.
- Login passwords are checked against a server-side Werkzeug hash.
- Sessions are HttpOnly, SameSite=Lax, and expire after eight hours.
- State-changing API requests require the session's CSRF token in `X-CSRF-Token`.
- Five failed login attempts from the same source address trigger a 15-minute in-process cooldown. For multi-worker or public deployments, add a shared rate-limit store at the reverse proxy or infrastructure layer.
- The homepage and static assets remain public so the login screen can load. Private API data and files remain protected.

## Important limitations / next security work

These controls do not complete a production security certification. A hardened Nginx example and a single-hop ProxyFix boundary now exist, but they must be installed and validated on the actual host. The daily backup systemd timer is also a template until enabled and monitored. Off-site retention, an actual production restore drill, external penetration testing, and review of every role-sensitive operation remain required. Existing SQLite files and uploaded files must be backed up before rollout. See SECURITY_OPERATIONS_RUNBOOK_AR.md.


## Pillow advisory exception

The runtime dependency audit currently excludes only `CVE-2026-137940` while the pinned Pillow release has no patched release available in the dependency index used by CI. The development dependency audit does not ignore it. The application source guard and `tests/test_pillow_imagemath_policy.py` prohibit use of `PIL.ImageMath`; this is a compensating control, not a claim that the upstream advisory is fixed. Re-run the dependency audit when a patched Pillow release is available and remove the ignore immediately after upgrading and validating it.
