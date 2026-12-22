# Security hardening addendum — applied to this package

Implemented in this archive:
- Application response headers now include CSP, HSTS, X-Frame-Options, nosniff, Referrer-Policy and restrictive Permissions-Policy.
- Exact-origin CORS allowlist through `MINTORA_ALLOWED_ORIGINS`; unknown Origin and invalid preflight requests are rejected; no wildcard credentials.
- New `security_audit_events` table with append-only SQLite UPDATE/DELETE rejection triggers. Existing `audit()` calls now write security events with UTC timestamp, actor, action, target, result, correlation ID and source IP.
- Nginx and Apache examples deny common hidden config, VCS, backup, database, key and log paths and disable directory listing.
- Secret scanner reports only type/file/line and never prints matched values.
- Tests added for headers, disallowed Origin and append-only audit behavior.

Not implemented / not claimed:
- Automatic provider key revocation or rotation. The providers in this project do not expose a common revocation interface, and no provider-specific administrative credentials/API permissions were supplied. Scanner findings require immediate provider-console/API revocation, replacement through a secret manager, redeployment and verification.
- WORM/SIEM-grade tamper resistance against a host/database administrator. SQLite triggers protect against ordinary application UPDATE/DELETE; production must ship audit events to a separately administered immutable log service.
- External penetration test, live HTTPS proxy test, dependency audit, provider end-to-end test, native mobile build or full runtime test in this environment.
- Nginx/Apache rules are deployment examples and must be installed in the actual edge-server configuration; placing them in the ZIP does not activate them.
