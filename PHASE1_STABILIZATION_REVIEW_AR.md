# MINTORA — Phase 1 Stabilization Review

**Baseline:** `Mintora_Full_Stack_V6`  
**Working branch:** `phase1-stabilization`  
**Review date:** 2026-12-23  
**Scope:** Existing web application and backend only. No new offices, mobile app, or product redesign in this phase.

## 1. Baseline selected

The working baseline is the GitHub branch `Mintora_Full_Stack_V6`, commit `4628e7d8a50eb6afc9fddab6cbd1e008c702b84f`.

The repository currently contains:
- `app.py`: Flask application and business/task workflows.
- `index.html`: Arabic RTL web interface.
- `quality_gate.py`, `run_checks.py`, `ruff.toml`: quality checks.
- `tests/test_core.py`, `tests/test_quality_gate.py`, `tests/test_web_smoke.py`.
- GitHub Actions quality workflow.
- Static Mintora logo assets.

The backend initializes 14 offices and ensures seven agent roles per office in its built-in integration self-test. The office catalog includes Digital Marketing (not Digital Photography).

## 2. Verified evidence

The latest GitHub Actions run inspected for the baseline was run #19, commit `4628e7d8a50eb6afc9fddab6cbd1e008c702b84f`, and completed successfully.

Its completed steps include:
- HTML parsing and inline JavaScript syntax checks with Node.
- Python compile check.
- Pytest.
- Application integration self-test (`python app.py --test`).
- Ruff.
- Bandit high-severity scan.

This proves those configured checks passed on that commit in GitHub Actions. It does not prove production readiness, live AI provider success, WhatsApp end-to-end operation, or comprehensive authorization/security.

## 3. Blocking findings to address

### P0 — Authentication and authorization
The reviewed Flask routes expose office, task, review, HR, upload, file-list, file-download, and task mutation APIs without an evident authentication/authorization guard in the route handlers reviewed. This is incompatible with a private owner-only control panel if the service is reachable by other devices or the public internet.

Required before any public/network deployment:
- Establish a server-side authenticated owner session.
- Protect every private API route, including file downloads and exports.
- Enforce authorization at the resource level, not merely at the UI.
- Add CSRF protection for cookie-authenticated state-changing requests.
- Add tests proving unauthenticated requests are rejected and sessions cannot access unauthorized resources.

Do not treat hiding controls in the HTML as access control.

### P1 — Upload and file access
The current upload route validates file extensions and has a 500 MB request limit, but the reviewed code does not establish content/MIME verification or malware scanning. File download routes also need the same authentication and ownership controls as other private resources.

Required:
- Apply per-file and aggregate size limits appropriate to the supported workflow.
- Validate actual file content and expected MIME type, not only the filename extension.
- Keep generated storage names separate from user-supplied names.
- Prevent untrusted file paths from being used for reads/deletes.
- Test malformed, oversized, mismatched, and path-traversal filenames.

### P1 — Data integrity and operational behavior
Review SQLite concurrency, backup/restore, interrupted task recovery, cleanup, and error handling with repeatable tests. Verify that startup does not overwrite existing user data and that test runs always use isolated temporary data.

### P1 — External integrations
Live AI provider and WhatsApp behavior must be tested separately from mocked/self-tests. Verify timeouts, retries, rate limits, provider fallback, webhook signature validation, and safe handling of missing credentials. Never commit API keys.

## 4. Phase 1 work sequence

1. Preserve the selected baseline and use this isolated branch.
2. Build a route inventory and map each endpoint to required authentication, authorization, CSRF, and input validation.
3. Implement owner authentication and default-deny protection without changing the existing UI workflow unnecessarily.
4. Harden upload, download, export, and destructive task/office operations.
5. Add regression tests for access control, file validation, and data isolation.
6. Run the full CI quality gate and record exact results.
7. Prepare a single runnable release candidate and a remaining-gaps report.

## 5. Acceptance criteria

Phase 1 is not complete until:
- Existing core office/task workflows remain functional.
- All private routes enforce server-side access control.
- File upload/download tests cover invalid and hostile inputs.
- Tests run in isolated temporary storage and do not alter user data.
- CI passes on the final Phase 1 commit.
- Any untested integration or deployment assumption is explicitly listed.

## 6. Explicit exclusions

This branch does not merge into `main` or the baseline branch. The owner-authentication and API-boundary P0 finding described above has now been implemented on this branch and passed the configured CI checks. Upload content inspection, malware scanning, production deployment hardening, and the remaining P1 items are still open. No new offices, mobile source, cloud customer service, lead generation, or competitor-monitoring office are included in Phase 1.

## 8. Implementation status — 2026-12-23

Implemented on `phase1-stabilization`:
- Removed the browser-side hardcoded password check from `index.html`.
- Added Flask login/logout/session endpoints with server-side Werkzeug password-hash verification.
- Protected all `/api/*` routes by default; only login and session-status endpoints are public.
- Added eight-hour owner sessions, HttpOnly/SameSite cookies, configurable Secure cookies, and CSRF validation for state-changing API requests.
- Added a five-failure / 15-minute in-process login cooldown.
- Updated the frontend to restore the authenticated session, attach CSRF tokens to API and upload requests, and call the server on logout.
- Added regression tests for anonymous API/file denial, successful login, CSRF rejection, logout, invalid credentials, and missing password-hash configuration.
- Added `SECURITY_SETUP.md` and `.gitignore` rules for secrets and local runtime data.
- Updated the GitHub Actions workflow to run on this stabilization branch.

Verification:
- GitHub Actions run #20 passed all configured checks, including HTML/JavaScript syntax, Python compilation, pytest, the application integration self-test, Ruff, and Bandit high-severity scan.
- GitHub Actions run #21 also passed the same configured checks.
- The latest run for the `.gitignore` commit completed all test and scan steps successfully at the time this report was updated; confirm its final workflow conclusion before treating the branch head as fully green.

Not yet verified:
- Running the new login flow on the owner's actual local machine.
- Real deployment behind HTTPS/reverse proxy.
- Shared rate limiting across multiple workers.
- Upload file content/MIME verification and malware scanning.
- Backup/restore, dependency audit, and external penetration testing.
- Live AI provider and WhatsApp end-to-end workflows.

The application is not approved for public internet exposure solely on the basis of these checks.


## 7. Finding confirmed in the web interface

The login form in `index.html` currently compares the username and password in browser-side JavaScript against the literal values `admin` and `ChangeMe123!`. This is not authentication: anyone who can load the page can inspect the JavaScript and bypass the screen or recover the password. The current screen must not be treated as protecting the backend or customer data.

The Phase 1 authentication repair must remove the literal credential from the frontend and move login verification to the Flask server using a password hash supplied/configured outside the repository, a strong session secret, secure cookie settings, server-side session checks, and route-level default-deny protection. Add logout/session-expiry and access-control regression tests. Do not commit a real password or secret to GitHub.
