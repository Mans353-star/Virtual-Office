# Mintora Phase 2–3 implementation notes

## Phase 2 — Manager AI and routing workflow

The existing V6 backend already had an LLM manager route, a seven-role office pipeline, model selection/fallback inside agent execution, QA monitoring, manager review, and task event logging. This branch adds a deterministic routing fallback for manager-provider failures:

- It compares normalized task text against office specialty/slug terms.
- It routes only when there is a non-zero, uniquely highest match.
- Ambiguous/no-match cases are escalated instead of guessed.
- The task log records whether deterministic fallback was used.

This is a conservative keyword fallback, not semantic understanding. It must not be treated as equivalent to a successful Manager AI plan.

## Phase 3 — Evaluation Flywheel / Detection

Added persistent records for:
- Per-task QA score and pass/fail.
- Task type and complexity.
- Hallucination and critical-error flags (currently default to false/zero; no automatic detector is claimed).
- Revision count and QA issues.
- Owner feedback (1–5 rating, accepted/rejected, notes, root cause).
- Institutional lessons with office/type, source task, confidence and active state.

New owner-authenticated endpoints:
- `POST /api/tasks/<task_id>/feedback`
- `GET /api/learning/lessons?office_id=<id>&limit=<n>`
- `POST /api/learning/lessons`
- `GET /api/learning/summary`

## Important boundaries

- Feedback and lessons are stored as operational records; they do not train model weights or silently modify prompts/code.
- Lesson retrieval is exposed, but automatic injection into every future prompt and evidence-based success prediction remain follow-up work.
- Hallucination/critical-error fields are schema-ready but are not yet automatically detected. A false value means “not detected/recorded”, not proof that none occurred.
- Lesson content should not contain passwords, API keys, personal data or confidential client material. Field-length limits are not encryption.
- SQLite and the current in-process task runner remain single-instance oriented.
- The authenticated APIs inherit the existing Flask session and CSRF boundary.

## Verification status

The new tests are included in the GitHub Actions pytest suite. Do not mark these phases complete until CI passes on the resulting commit and local login/configuration is verified on the owner's machine. No live provider test is implied.
