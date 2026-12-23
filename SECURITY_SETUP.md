# Mintora owner authentication — setup guide

The Phase 1 branch now authenticates the owner in Flask. The browser no longer decides whether a password is correct.

## Required environment variables

- `MINTORA_ADMIN_USERNAME`: owner login name (defaults to `admin`).
- `MINTORA_ADMIN_PASSWORD_HASH`: Werkzeug password hash. Never put the plain password in this variable or in source code.
- `MINTORA_SESSION_SECRET`: long random secret used to sign session cookies. Use a different value per deployment.
- `MINTORA_ENV`: set to `production` only behind HTTPS. Production startup refuses to run without a session secret of at least 32 characters.
- `MINTORA_COOKIE_SECURE`: optional. Set to `1` when serving over HTTPS. Do not set it for plain HTTP localhost testing.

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

This change establishes owner-only access at the API boundary; it does not complete a production security certification. Before internet exposure, Mintora still needs HTTPS/reverse-proxy configuration, a persistent shared rate limiter for multiple workers, upload content inspection and malware scanning, backup/key-management review, dependency scanning, and an external penetration test. Existing SQLite files and uploaded files should be backed up before rollout.
