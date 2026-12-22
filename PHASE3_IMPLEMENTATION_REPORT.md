# MINTORA Phase 3 — Evaluation Flywheel Implementation Report

## Scope implemented
- Added a structured QA contract: score (0–100), pass/fail, hallucination flag, critical-error list, feedback, and root cause.
- Full QA is retained for medium and complex tasks. Simple tasks retain the approved 15% deterministic sample policy.
- Added configurable thresholds: `QUALITY_MIN_SCORE_MEDIUM` (default 80), `QUALITY_MIN_SCORE_COMPLEX` (default 85), and `QUALITY_PASS_THRESHOLD` (fallback 80).
- A candidate is rejected when its score is below the applicable threshold, the QA response is malformed, hallucination is detected, or critical errors are reported.
- Rejected candidates are revised up to `MAX_REVISIONS`; if still failing, the task ends in `quality_rejected` and no report is published as a successful deliverable.
- Added `evaluation_events` and `institutional_lessons` tables using additive SQLite initialization. QA rejections, agent failures, and human rejections produce root-cause/lesson records.
- Added authenticated endpoints:
  - `POST /api/tasks/<task_id>/feedback/reject` — records human rejection, root cause, lesson, and prevention.
  - `GET /api/tasks/<task_id>/evaluation` — returns evaluation history and lessons for the task owner.
- Lesson, prevention, reason, and root-cause content is encrypted at rest using the existing field-encryption helper. No credentials or raw request payloads are copied into institutional lessons.

## Verification performed
- `python -m compileall` passed for the project Python modules and tests.
- Four focused Evaluation Flywheel unit tests passed: threshold rejection, hallucination rejection, critical-error rejection, and SQLite schema persistence.
- Full Flask/API suite was not run because Flask is not installed in this environment and package installation is unavailable (network/DNS unavailable).
- Live model QA behavior was not tested because provider credentials and live connectivity were not available.

## Important boundary
The QA hallucination and critical-error flags are model-assessed signals, not a mathematical guarantee that every hallucination is detected. High-risk outputs still require the existing human-approval workflow. Institutional lessons are task-scoped and encrypted; this phase does not automatically retrieve lessons into future prompts or train model weights.
