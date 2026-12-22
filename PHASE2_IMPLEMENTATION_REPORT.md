# MINTORA — Phase 2 Implementation Report

## Implemented
- Added `mintora/manager.py`: Manager AI planning contract covering semantic intent, task decomposition, ROI/priority, office routing/parallel groups, risk detection and a single recommended action.
- Integrated Manager AI planning into `mintora/pipeline.py` for medium/complex, low-confidence and unclassified tasks. High-confidence simple tasks retain the Phase 1 manager-bypass/cost policy. Provider failure in the manager planning call falls back to deterministic routing.
- Added an explicit critical-action gate. Financial, legal, security, external-publication/send and irreversible-delete terms pause a task in `awaiting_approval`. Approval is bound to a deterministic digest of the exact task title and description plus a visible summary; changing the task changes the digest.
- Added `/api/tasks/<task_id>/approve-action` for authenticated, owner-scoped, task-bound approvals.
- Added `mintora/whatsapp.py` and authenticated request/transition APIs. State path: received → customer_approved → planned → in_progress → result_ready → (result_rejected → planned) or final_approved. Approval records are action-digest-bound; rejection requires a reason.
- Added post-sale follow-up record creation when a WhatsApp request is closed.
- Added SQLite tables: `task_action_approvals`, `whatsapp_requests`, `whatsapp_approvals`, `post_sale_followups`.
- Strengthened provider cooldown to include network/transport failures in addition to HTTP 429/5xx. Existing fallback chain remains in place.
- Added provider prompt-cache hints for Anthropic ephemeral system prompt caching and OpenAI `prompt_cache_key`.
- Preserved startup recovery: `run.py` calls `recover_interrupted()` and relaunches recovered tasks.

## Files changed
- `mintora/manager.py` (new)
- `mintora/whatsapp.py` (new)
- `mintora/pipeline.py`
- `mintora/providers.py`
- `mintora/db.py`
- `mintora/app.py`
- `tests/test_phase2_orchestration.py` (new)

## Verification
- Python compileall over the project: PASS.
- New orchestration test suite: 5/5 PASS.
- Tests cover critical-action detection, task-specific approval digest, deterministic fallback planning, action-bound WhatsApp approvals, and rejection-reason enforcement.
- Flask HTTP/API integration tests: NOT RUN because Flask is absent in the execution environment and package installation is blocked by unavailable network access.
- Live provider tests: NOT RUN; no provider credentials or network access were available.
- Full end-to-end WhatsApp delivery: NOT IMPLEMENTED. The lifecycle/state APIs and approval ledger are implemented, but no WhatsApp Business API transport, inbound webhook signature verification, outbound message sender, or delivery-status callback is configured. Public API transitions to `sent`/`closed` are blocked until a trusted transport adapter is connected.
- Prompt caching is provider-specific: explicit hints are sent to Anthropic and OpenAI; Gemini caching is not implemented in this phase.

## Operational boundaries
- Existing task runner remains a single-process daemon-thread queue guarded by `LOCK_RUN`; it is not a distributed worker queue.
- Manager AI planning is best-effort. If the provider call fails, deterministic routing and local critical-action checks remain active.
- Critical-action detection is conservative keyword-based detection; production hardening should add semantic risk classification and adversarial tests before enabling unattended execution.
- The WhatsApp workflow currently requires authenticated application-side state transitions; external WhatsApp transport and webhook integration remain a deployment task.
