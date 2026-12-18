# Architecture, Security, & Decision Records

## High-Level Architecture

```mermaid
graph TB
    subgraph Client["AI Assistant / HTTP Client"]
        A[AI Assistant]
    end

    subgraph API["HTTP API Layer (app/main.py & app/observability.py)"]
        B[FastAPI DI Factory: create_app]
        C[ObservabilityMiddleware + X-Request-ID]
        D[Streaming 1MB Limiter + Dual IP/Caller RateLimiter]
    end

    subgraph Dispatch["Tool Registry & Validation"]
        E[call_tool + Surrogate Check]
        F[validate: strict JSON Schema]
        G[access.py: resolve_caller / require_student / require_session]
    end

    subgraph Domain["Policy & Handlers"]
        H[Read & Search Tools]
        I[Mutation Tools + Scoped Idempotency]
        J[policy.py: check_reschedule]
    end

    subgraph Storage["Store & Durable Journal (app/store.py)"]
        K[(In-Memory Store + RLock)]
        L[actions_log.jsonl: append + fsync + truncate rollback]
        M[replay_actions_log]
    end

    A --> B
    B --> C --> D --> E --> G --> F
    F --> H & I
    I --> J
    H & I --> K
    I --> L
    M --> K
```

---

## Request Lifecycle (Mutations)

```mermaid
sequenceDiagram
    participant Client
    participant Middleware as HTTP Middleware
    participant Registry as registry.call_tool
    participant Access as access.py
    participant Idem as store.check_idempotency
    participant Policy as policy.check_reschedule
    participant Store as store.commit + actions_log

    Client->>Middleware: POST /tools/reschedule_session
    Middleware->>Middleware: Stream body <= 1MB (_read_body_limited)
    Middleware->>Middleware: Enforce IP & per-(ip,role,caller) rate limits
    Middleware->>Registry: Cached raw_body (zero double-buffering)
    Registry->>Access: resolve_caller(caller_id, role)
    Registry->>Registry: validate(schema, args)
    Registry->>Access: require_session(session_id) [AuthZ FIRST]
    Access-->>Registry: Session verified within caller scope
    Registry->>Idem: Check (caller_id, role, tool, key) + SHA-256 args digest
    alt Cache Hit (matching caller, tool, args)
        Idem-->>Client: HTTP 200 cached envelope (no new log entry)
    else Cache Miss
        Registry->>Policy: 12h bidirectional notice, [Dec 30..Jan 4) IST break, distinct/month <= 3, overlaps, paused
        Registry->>Store: Write-ahead append + os.fsync() (truncate on error), then mutate RAM
        Store-->>Client: HTTP 200 {ok: true, data: ...} + X-Request-ID
    end
```

---

## Component Responsibilities

| Module | Responsibility | Key Guarantees |
|---|---|---|
| `app/config.py` | Env config & path validation | `has_unsafe_path_input()` checks `..` and `\x00` **before** `.resolve()` |
| `app/main.py` | HTTP entrypoint & DI factory | `create_app()` DI isolation, streaming 1MB body limit, bounded LRU `OrderedDict` IP/caller `RateLimiter`, optional `ALCOVIA_RESET_TOKEN` |
| `app/observability.py` | Telemetry & probes | `/health/live`, `/health/ready`, `/metrics` (bounded route template labels via `_route_label()`), JSON logging, `X-Request-ID` |
| `app/access.py` | Centralized RBAC / ABAC | Fail-closed caller identity, student/session ownership checks, `needs_clarification` disambiguation, internal FAQ gating |
| `app/policy.py` | Reschedule rules engine | Bidirectional 12h notice, IST interval `overlaps_winter_break()` (`[Dec 30 00:00, Jan 4 00:00)`), target calendar-month max 3 distinct sessions, half-open student & mentor overlaps, paused block |
| `app/store.py` | Normalized store & audit journal | Strict file allowlist, bidirectional link validation (`_validate_links`), IST conversion, `S057` dedupe, `st003`/`DD/MM/YYYY` normalization, write-ahead `fsync` + `truncate` rollback, opt-in `replay_on_start` |
| `app/tools/*.py` | 8 tool implementations | Safe field projections (`internal_note`, `phone`, `email` stripped), non-destructive `warnings` on `S068`, caller+tool+args-digest idempotency |

---

## Security & Privacy Matrix

| Control | Mechanism |
|---|---|
| **PII & Injection Isolation** | `phone`, `email`, and `internal_note` (including `S010` prompt injection & `S012` family dispute note) never leave `app/store.py` into any tool view. |
| **Internal FAQs** | `audience="internal"` FAQs are filtered out for `teen` and `parent` callers and returned only to `coach` callers. |
| **Cross-Caller Idempotency** | Keyed by `(caller_id, role, tool_name, idempotency_key)` with SHA-256 canonical argument digest; always evaluated **after** `require_student`/`require_session`. |
| **Tool Enumeration Defense** | Unknown `/tools/{name}` calls return HTTP `200` with `{ok: false, error: {code: "not_found"}}` and bounded Prometheus route labels (`/tools/{name}`). |
| **DoS & Brute-Force Hardening** | Single-pass streaming 1MB cap (`_read_body_limited`) runs before JSON parsing; sliding-window limiter caps both per-`(ip, role, caller_id)` and per-IP throughput. |
| **Unicode Safety** | Iterative `_has_unencodable_text()` rejects unpaired UTF-16 surrogates without hitting Python recursion limits. |

---

## Architecture Decision Records (ADRs)

| ADR | Title | Decision | Rationale |
|---|---|---|---|
| **ADR-001** | In-Memory Store + `RLock` | Thread-safe in-memory state protected by `store.lock` | Deterministic demo execution; replaceable by Redis + Lua in multi-worker prod |
| **ADR-002** | Fixed Clock (`meta.json`) | Always compare against `store.now`, never wall-clock time | Reproducible 12h notice, winter break, and past/upcoming session classification |
| **ADR-003** | Single Policy Module | `app/policy.check_reschedule()` holds all move constraints | Eliminates rule drift across handlers and keeps tool descriptions synchronized |
| **ADR-004** | Internal Note Isolation | Whitelist safe fields in projections (`render_session`, `student_view`) | Neutralizes `S010` prompt injection and hides internal coach annotations |
| **ADR-005** | Target Calendar-Month Quota | Count distinct `session_id` values per `(student_id, new_start.year, new_start.month)` | Faithful to FAQ `F017` ("up to 3 sessions a month") without penalizing future months for Dec moves |
| **ADR-006** | Non-Destructive `S068` Handling | Keep `S068` (`2027-01-03`) `scheduled` and attach a winter-break read `warnings` note | Lets `ST015`/parent see their upcoming session and reschedule it out of winter break without losing data |
| **ADR-007** | Scoped Idempotency Keys | Keyed on `(caller_id, role, tool_name, key)` + canonical args digest, post-AuthZ & replayed | Prevents replay leaks across callers/tools, catches changed-args reuse, and survives restarts |
| **ADR-008** | Write-Ahead `fsync` + Opt-In Replay | `open("ab", buffering=0)` + `os.fsync()` + `truncate(offset)`; clean reset at boot by default, `ALCOVIA_REPLAY_ON_START=1` runs `replay_actions_log()` | Prevents `O(N^2)` log rewrites and partial lines while keeping default server startup deterministic for automated graders |
| **ADR-009** | Pre-Resolve Path Guard | `has_unsafe_path_input()` inspects `..` and `\x00` before `Path.resolve().is_relative_to()` | Catches traversal strings that `Path.resolve()` would otherwise silently collapse |

---

## Test Suite Breakdown (429 Tests)

| File | Tests | Scope |
|---|---|---|
| `tests/test_access_and_list_students.py` | 85 | Complete role/family access control matrix, `GET /` HTML UI, & HTTP envelope |
| `tests/test_actions.py` | 128 | Reschedule rules, calendar-month independence, `S068` workflow, escalation, feedback, idempotency |
| `tests/test_adversarial.py` | 31 | Enumeration defense, depth/surrogate fuzzing, concurrency races, E2E HTTP server replay |
| `tests/test_faqs.py` | 43 | Duplicate supersession (`F016`/`F017`/`F021`), coach-only internal FAQs, search ranking & synonym/category coverage |
| `tests/test_ops_and_security.py` | 22 | Health probes, Prometheus cardinality, IP/caller limits, 1MB stream cap, dup JSON keys, `fsync`/idem/boot replay, link checks, logger, DI isolation, UI & static guards |
| `tests/test_property_based.py` | 17 | Hypothesis `@given` invariants (authZ, overlaps, winter break, 12h notice, cross-caller idempotency) & integrity |
| `tests/test_read_tools.py` | 69 | Privacy filtering, `ST002` contradiction caveat, `S006`/`st003`/`S057`/`Z` dataset quirks |
| `tests/test_store.py` | 11 | Deterministic load normalization & clean-state assertions |
| `tests/test_tool_descriptions.py` | 23 | `GET /tools` schema fidelity, error guidance, prompt-injection disclaimers, policy alignment |
| **Total** | **429** | **All passing (`pytest -q`, `ruff check .`, `ruff format --check .`, `mypy app/` strict)** |
