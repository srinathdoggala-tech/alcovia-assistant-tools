# Alcovia Assistant Tool Layer

HTTP tool layer implementing the 8 permission-checked tools, strict privacy filtering, scheduling policy enforcement, write-ahead audit logging, and runtime observability for the Alcovia AI assistant.

## Quick Start

```bash
python -m venv .venv
.venv/Scripts/activate        # Windows (or: source .venv/bin/activate on Linux/macOS)
pip install -e ".[dev]"
python -m app                 # Starts FastAPI/Uvicorn on http://0.0.0.0:8000
```

## Endpoints

| Endpoint | Purpose |
|---|---|
| `GET /tools` | Tool specs, schemas, policy guidance, and OpenAPI-style examples |
| `POST /tools/{tool_name}` | Execute a tool (`{caller_id, role, args}`); always returns HTTP 200 `{ok, data \| error}` |
| `POST /reset` | Restore fixture state & clear audit log (`X-Reset-Token` if `ALCOVIA_RESET_TOKEN` set) |
| `GET /health/live` | Process liveness probe |
| `GET /health/ready` | Store readiness probe (`503` if uninitialized) |
| `GET /metrics` | Prometheus metrics (`alcovia_requests_total`, `alcovia_tool_calls_total`, `alcovia_idempotency_hits_total`, etc.) |

## Architecture & Guarantees

- **Strict Access & Privacy (`app/access.py`, `app/store.py`):** Fail-closed role/ownership resolution (`teen`, `parent`, `coach`), multi-parent/multi-child disambiguation (`needs_clarification`), field allowlisting omitting `phone`, `email`, and `internal_note` (neutralizing `S010` prompt injection & `S012` private note), and coach-only visibility for `internal` FAQs.
- **Scheduling Policy (`app/policy.py`):** Enforces bidirectional 12-hour notice, IST interval overlap against winter break (`Dec 30 – Jan 3` inclusive), `<= 3` distinct rescheduled sessions per student per target calendar month, half-open `[start, end)` student + mentor overlap detection, and active-student checks. Session `S068` (`2027-01-03`) stays `scheduled` with a non-destructive read `warnings` note so `ST015` can reschedule it out of break.
- **Scoped Idempotency & Audit Durability (`app/store.py`, `app/tools/actions.py`):** Mutation idempotency keys are scoped to `(caller_id, role, tool_name, key)` + canonical argument SHA-256 digest and checked **after** `require_student`/`require_session`. `actions_log.jsonl` uses write-ahead `append + os.fsync()` with `truncate(offset)` rollback and deterministic `replay_actions_log()`.
- **HTTP Hardening & DI (`app/main.py`, `app/config.py`):** `create_app()` dependency-injection factory, single-pass streaming 1MB body limit before JSON parsing, dual bounded LRU IP/caller `RateLimiter`, `X-Request-ID` tracing, and pre-`resolve()` `..`/NUL-byte path traversal guards.

## Verification

```bash
pytest -q        # 414 passed (includes Hypothesis property tests & adversarial/security suites)
ruff check .     # 0 lint errors
mypy app/        # 0 type errors across 17 source files
```

Full architecture diagrams, ADRs, security matrix, Docker/Kubernetes setup, and CI details:
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)
