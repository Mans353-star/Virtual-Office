# MINTORA — Phase 3 final delivery candidate

Phase 3 extends the supplied Phase 2 source tree; it does not replace its 14 offices, 98 agents, router, or three AI-provider adapters. Read `PHASE2.md` and `PHASE3.md` before deployment.

## Backend

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
cp .env.example .env
# Set SECRET_KEY, MINTORA_DATA_KEY, MINTORA_ADMIN_PASSWORD and provider keys.
python run.py
```

Login with `POST /api/auth/login` and JSON `{ "email": "...", "password": "..." }`. Use `Authorization: Bearer <access_token>`. Task submission requires explicit consent (`POST /api/auth/consent`) and an `Idempotency-Key` header. See `PHASE3.md` for exact endpoint flow and known deployment boundaries.

## Mobile

```bash
cd mobile
npm install
cp .env.example .env
npm run typecheck
npx expo start
```

Use a reachable HTTPS API origin in `EXPO_PUBLIC_API_URL`; never put AI provider credentials in Expo environment variables. Native iOS/Android release builds require their respective platform toolchains.

## Verification

```bash
python -m compileall -q mintora run.py tests
python -m unittest discover -s tests -v
```

Tests require the dependencies from `requirements.txt`. Live provider E2E requires valid provider credentials and is not simulated by the unit suite.


## Security hardening addendum
See `deploy/SECURITY_OPERATIONS.md` and the Nginx/Apache deny-rule examples. Configure exact `MINTORA_ALLOWED_ORIGINS` values before enabling browser clients. The package includes an append-only audit table and a local secret-pattern scanner. Provider-key revocation/rotation still requires provider-supported API access or administrator action; no automatic revocation is claimed.


## Phase 2 implementation
See `PHASE2_IMPLEMENTATION_REPORT.md` for Manager AI orchestration, task-bound human approvals, WhatsApp lifecycle state APIs, provider fallback/cooldown and prompt-caching implementation boundaries.
