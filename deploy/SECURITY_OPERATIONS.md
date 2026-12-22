# Security deployment and incident operations

## Web server boundary
- Keep `.env`, `.git`, database/WAL files, logs, backups and secret files outside the web root.
- Disable directory listing and include the matching Nginx or Apache deny rules.
- Bind Flask/Gunicorn to loopback/private network only; expose only the TLS reverse proxy.
- Configure `MINTORA_ALLOWED_ORIGINS` as a comma-separated exact allowlist, e.g. `https://app.example.com`. Empty means browser cross-origin requests are denied. Never use `*` with credentials.
- HSTS is emitted by the application; deploy only behind HTTPS and verify the proxy preserves it.

## Append-only audit
`security_audit_events` records UTC time, actor, action, target, result, correlation ID, source IP and redacted metadata. SQLite triggers reject UPDATE and DELETE. Export/ship logs to a separately administered append-only/WORM log service for production; a local DB administrator can still drop triggers or alter the database file.

## Secret incident response
Run `python tools/secret_scan.py .` in CI and against source, build artifacts, deployment configuration and available logs. The scanner never prints matched secret values.
A detected key is an incident: disable the affected provider integration, revoke the exposed key in the provider's authorized console/API, issue a replacement, update the server-side secret manager, redeploy, and verify with a provider-authenticated health check. Record the incident and remediation in the audit/SIEM system.
IMPORTANT: this package does not implement provider-specific key revocation APIs. It cannot honestly claim automatic revocation or rotation. If a provider offers no supported revocation API, the integration must remain disabled until an administrator completes revocation and replacement. Do not put replacement secrets in source control or logs.

## Verification
Run `pytest -q`, `python tools/secret_scan.py .`, and verify externally that `/.env`, `/.git/config`, `/backup.zip`, and database/WAL paths return generic 403/404 responses. Verify CORS from an allowed and disallowed Origin and verify HSTS/CSP/XFO headers over HTTPS.
