# Alcovia SDE Intern Take-Home — Submission

**Candidate**: [Your Name]
**Repo**: https://github.com/youruser/alcovia-submission
**Run**: `pip install -e . && python -m app` (port 8000)
**Test**: `python -m pytest -q` (373 pass)

## Highlights
- ✅ All 8 tools + GET /tools, POST /reset
- ✅ Zero privacy leaks (13-fragment scan on every response)
- ✅ Reschedule policy: 12h notice, winter break, 3/month (calendar), overlap, paused block
- ✅ Midnight-crossing sessions supported (no arbitrary 07–21 window)
- ✅ 373 tests including adversarial fuzz, concurrency, e2e server replay
- ✅ Fixed clock, atomic action log, idempotent-ready
- ✅ Ruff lint clean, modern pyproject.toml

## Judgment Calls (Documented)
1. Monthly limit = calendar month of new session (not request month)
2. S068 auto-cancelled at load (violates F016 winter break)
3. Policy refusals = invalid_request (business rule violation)