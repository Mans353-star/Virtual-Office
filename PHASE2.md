# MINTORA — Phase 2: AI Engine and Pipeline

## Delivered
- Anthropic Claude, OpenAI, and Google Gemini HTTP adapters.
- Configurable provider fallback, model tiers, request timeouts, and provider cooldown after HTTP 429/5xx.
- Deterministic semantic keyword routing over all 14 offices; ambiguous/unclassified requests go to HR (`AUTO_ESCALATE_TO_HR = True`).
- Seven sequential agents: manager, analyst, research, execution, monitor, reporting, communication.
- Monitor score 0–100, configurable threshold (default 78), up to two revision attempts.
- Daemon-thread task execution, `LOCK_RUN`, HTTP 202 submission, persistent pipeline steps and task-log events.
- Interrupted-task recovery on startup and report persistence.
- `GET /api/tasks/<task_id>/output` returns report data when ready.

## Setup
Install dependencies, copy `.env.example` to `.env`, and configure one or more provider keys. Keys must remain on the backend only. Model identifiers are configurable using the `*_MODEL_BALANCED`, `*_MODEL_STRONG`, and `*_MODEL_FAST` environment variables. Verify the selected model IDs against the provider account before production deployment because provider catalogs can change.

```bash
pip install -r requirements.txt
cp .env.example .env
python run.py
```

Submit a task:
```bash
curl -X POST http://127.0.0.1:5000/api/tasks -H 'Content-Type: application/json' -d '{"title":"Build a Python REST API","description":"Create and test a small Flask API"}'
```
The API returns 202; poll `GET /api/tasks/<task_id>` until `done` or `failed`.

## Known boundaries
- `LOCK_RUN` serializes the pipeline within one Python process. This is a single-process execution design, not a distributed queue; multi-worker production deployment needs a shared queue/lock backend.
- Push notification delivery (FCM/APNs), SSE/WebSocket streaming, provider batch/caching, authentication, rate limiting, TLS/pinning, and the mobile app are reserved for Phase 3.
- The routing is a deterministic keyword classifier, not an LLM-based semantic embedding classifier. It safely escalates unclear matches to HR; richer semantic routing can be configured in a later iteration.
- Provider keys and endpoint calls are real; successful live end-to-end provider execution requires valid credentials and provider-side model access.
