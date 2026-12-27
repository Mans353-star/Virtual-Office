# Backend structure and safe refactoring boundaries

The Flask backend is being modularized one bounded domain at a time. `app.py` remains the composition root for authentication, tenant-scoped request context, task orchestration and route registration. It is not being split mechanically because many older routes share session, database and worker context.

## Newly separated usage/compliance domain

- `provider_usage_capture.py`: context-local handoff of native usage metadata from one provider SDK response. It does not persist data.
- `platform_usage_ledger.py`: append-only SQLite persistence, idempotent event insertion, tenant/provider/model/month aggregation and SHA-256 monthly archive creation.
- `platform_usage_routes.py`: owner-only Flask Blueprint for dashboard summaries, usage archive download and combined compliance archive download.
- `local_compliance_center/reconcile.py`: offline local import and provider-statement reconciliation; no network access or API secrets.

## Existing domain modules

- `mintora_tenants.py`: tenant registry, tenant lifecycle and database path resolution.
- `mintora_security.py`: authentication/session and security primitives.
- `agent_profile_registry.py` + `office_logic/*.json`: office role profiles.
- `office_reference_registry.py` + `office_references.json`: reference governance.
- `supervisor_agent.py`: final review policy.
- `storage_backend.py` / `google_drive_adapter.py`: result storage adapters.
- `media_worker.py` / `media_proxy.py`: media processing and proxy preparation.
- `search_index.py`: tenant/office-scoped search index.

## Rules for future extraction

1. Move one coherent domain at a time behind a small interface or Blueprint factory.
2. Preserve existing URL paths, request/response shapes, session checks, CSRF behavior and tenant database context.
3. Keep tenant data isolated; any platform-wide aggregation must be explicit and accessible only to the platform superadmin.
4. Add tests for authorization, error paths and data isolation before removing the old implementation.
5. Run Python compilation, frontend checks, unit/integration tests, Ruff and Bandit before accepting each extraction.
6. Do not move all of `app.py` in one pass. Its current size is a reason to create stable boundaries, not a reason to perform a risky mechanical rewrite.
