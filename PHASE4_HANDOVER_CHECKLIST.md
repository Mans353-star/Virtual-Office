# Phase 4 Handover Checklist

- [x] Preserve Phase 1–3 source and approved policies.
- [x] Add reproducible pytest configuration.
- [x] Add backend lint/security/coverage CI workflow.
- [x] Add integrity tests for 14 offices / 98 agents and SQLite phase tables.
- [x] Run compileall.
- [x] Run 16 runnable focused tests.
- [x] Run secret scan (0 findings).
- [ ] Full pytest suite (blocked by missing Flask dependency in current environment).
- [ ] Backend coverage >= 80% (observed focused-suite coverage: 29%).
- [ ] Ruff, Pylint, Bandit and frontend lint execution.
- [ ] Mobile dependency installation and TypeScript check.
- [ ] Android/iOS native build and device-level RTL/theme/polling verification.
- [ ] Live provider and WhatsApp transport end-to-end verification.

Do not mark the project production-ready until all unchecked release gates are closed.
