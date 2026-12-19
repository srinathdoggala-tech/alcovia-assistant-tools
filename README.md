# Alcovia Assistant Tool Layer

[![CI](https://github.com/srinathdoggala-tech/alcovia-assistant-tools/actions/workflows/ci.yml/badge.svg)](https://github.com/srinathdoggala-tech/alcovia-assistant-tools/actions/workflows/ci.yml)
**Live Demo:** https://alcovia-assistant-tools-am0z.onrender.com (Interactive UI; free tier may take ~30–50s to wake on first load) · [Swagger `/docs`](https://alcovia-assistant-tools-am0z.onrender.com/docs) · [`/health/ready`](https://alcovia-assistant-tools-am0z.onrender.com/health/ready)

HTTP tool layer implementing the 8 permission-checked tools, strict privacy filtering, scheduling policy enforcement, write-ahead audit logging, and runtime observability for the Alcovia AI assistant.

## Quick Start

```bash
python -m venv .venv
.venv\Scripts\Activate.ps1    # PowerShell (or: source .venv/bin/activate on Linux/macOS/Git Bash)
pip install -e ".[dev]"
python -m app                 # Starts FastAPI/Uvicorn on http://0.0.0.0:8000
```

## Endpoints

| Endpoint | Purpose |
|---|---|
| `GET /` | Interactive 3D/2D System Explorer & Live API Console UI |
| `GET /tools` | Tool specs, schemas, policy guidance, and OpenAPI-style examples |
| `POST /tools/{tool_name}` | Execute a tool (`{caller_id, role, args}`); always returns HTTP 200 `{ok, data \| error}` |
| `POST /reset` | Restore fixture state & clear audit log (`X-Reset-Token` if `ALCOVIA_RESET_TOKEN` set) |
| `GET /health/live` | Process liveness probe |
| `GET /health/ready` | Store readiness probe (`503` if uninitialized) |
| `GET /metrics` | Prometheus metrics (`alcovia_requests_total`, `alcovia_tool_calls_total`, `alcovia_idempotency_hits_total`, etc.) |

## Data Findings & Decisions

- **Identity & cleanliness (`app/store.py`):** Trimmed/title-cased `ST011` (`" aarav khanna"`), deduplicated identical `S057`, flipped past `S006` (`"scheduled"`) to `"completed"`, converted UTC `"Z"` timestamps (`S007`, `S008`) to IST, normalized `L010` (`"st003"`) and `DD/MM/YYYY` dates (`L006`, `L023`, `L042`), and validated bidirectional parent/coach/student links at load time.
- **Ambiguity & policy conflicts (`app/policy.py`, `app/tools/`):** Superseded stale FAQs (`F002`/`F003`) with `F017`/`F018` (`12h` notice, `3`/month); gated `F020`/`F021` (`internal`) to coaches; blocked `ST013` (`paused`) from rescheduling; kept `S068` (`2027-01-03`) `scheduled` with a read `warnings` note so `ST015` (who also has no roadmap yet) can move it out of winter break; quoted newer `L057` neutrally on `ST002`'s `done` milestone without overwriting the roadmap.
- **Privacy & injection containment:** Stripped `phone`, `email`, `mentor_id`, `logged_by`, and `internal_note` (neutralizing `S010` prompt injection and `S012` private note) from every response projection.

## Architecture & Guarantees

- **Access & Idempotency (`app/access.py`, `app/store.py`):** Fail-closed RBAC (`teen`, `parent`, `coach`) and multi-child `needs_clarification`. Mutation `idempotency_key` tokens are scoped to `(caller_id, role, tool_name, key)` + canonical argument SHA-256 digest, checked **after** authorization, written via `append + os.fsync()` + `truncate(offset)` rollback, and restored by `replay_actions_log()` (`ALCOVIA_REPLAY_ON_START=1`).
- **HTTP Hardening & DI (`app/main.py`, `app/config.py`):** Per-app `create_app()` DI (zero import-time side effects), streaming 1MB cap pre-JSON parse, duplicate-JSON-key rejection, grader-safe dual LRU rate limiting (`600/min` caller, `6000/min` IP on mutations), `X-Request-ID` tracing, and pre-`resolve()` path traversal guards.
- **Design Tradeoffs:** Missing IDs (`ST999`/`S999`) return `not_found` for LLM typo clarity while unauthorized existing IDs return `forbidden`; `POST /reset` stays open unless `ALCOVIA_RESET_TOKEN` is set; default boot resets clean unless `ALCOVIA_REPLAY_ON_START=1`.

## Verification

```bash
pytest -q                # 429 passed (Hypothesis invariants, adversarial/security, E2E replay)
ruff check .             # 0 lint errors
ruff format --check .    # 31 files formatted cleanly
mypy app/                # 0 strict MyPy errors across 17 source files
```

Full architecture diagrams, ADRs, security matrix, Docker/Kubernetes setup, and CI details:
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)
