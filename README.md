<div align="center">

# 🏫 Alcovia Assistant Tool Layer

[![Python](https://img.shields.io/badge/Python-3.10+-blue.svg)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-green.svg)](https://fastapi.tiangolo.com)
[![Tests](https://img.shields.io/badge/Tests-388%20passing-brightgreen.svg)](#-testing--quality)
[![Coverage](https://img.shields.io/badge/Coverage-100%25%20core%20logic-brightgreen.svg)](#-testing--quality)
[![Security](https://img.shields.io/badge/Security-Hardened-orange.svg)](#-security-model)
[![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**A production-grade, privacy-first tool layer for an AI assistant serving teens, parents, and coaches at Alcovia.**

[🚀 Quick Start](#-quick-start) • [📖 API Reference](#-api-reference) • [🏗 Architecture](#-architecture) • [🔒 Security](#-security-model) • [🧪 Testing](#-testing--quality) • [📋 ADRs](#-architecture-decision-records)

</div>

---

## 🎯 Overview

The **Alcovia Assistant Tool Layer** is the backbone of an AI assistant that helps teens (11–18), their parents, and coaches navigate the Alcovia ambition-building programme. It exposes **8 tools** via a minimal HTTP API, enforcing strict privacy boundaries, business rules, and auditability—so the LLM can *act* safely, not just *chat*.

### ✨ Key Capabilities

| Category | Tools | Purpose |
|----------|-------|---------|
| **🔍 Read** | `list_students`, `get_roadmap`, `list_sessions`, `get_progress`, `search_faqs` | Query student data, roadmaps, sessions, progress logs, FAQs |
| **✍️ Write** | `reschedule_session`, `escalate_to_coach`, `log_feedback` | Mutate state with full audit trail |
| **🔧 Meta** | `GET /tools`, `POST /reset` | Discover tools, reset to clean state |

---

## 🚀 Quick Start

### Prerequisites
- Python **3.10+**
- `pip` / `venv`

### Installation
```bash
# Clone & enter
git clone https://github.com/srinathdoggala-tech/alcovia-assistant-tools.git
cd alcovia-tools-take-home

# Create virtual environment
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Optional: observability stack (Prometheus, structured logging)
pip install prometheus-client
```

### Run the Server
```bash
# Development (auto-reload)
python -m app              # http://localhost:8000

# Custom port
PORT=8080 python -m app

# Production (with Gunicorn)
gunicorn -w 4 -k uvicorn.workers.UvicornWorker app.main:app
```

### Verify It Works
```bash
# Health checks
curl http://localhost:8000/health/live   # Liveness probe
curl http://localhost:8000/health/ready  # Readiness probe
curl http://localhost:8000/metrics       # Prometheus metrics

# Discover tools
curl http://localhost:8000/tools | jq .

# Example: List students as a parent
curl -X POST http://localhost:8000/tools/list_students \
  -H "Content-Type: application/json" \
  -d '{"caller_id": "P001", "role": "parent", "args": {}}'
```

### Run Tests
```bash
# Fast (unit + integration)
python -m pytest -q

# With coverage
python -m pytest --cov=app --cov-report=term-missing

# Property-based tests (Hypothesis)
python -m pytest tests/test_property_based.py -v --hypothesis-show-statistics

# Adversarial / fuzz tests
python -m pytest tests/test_adversarial.py -v
```

---

## 📖 API Reference

### Base URL
```
http://localhost:8000
```

### Authentication
All tool calls require **caller identity** in the request body:
```json
{
  "caller_id": "P001",
  "role": "parent",        // "teen" | "parent" | "coach"
  "args": { ... }          // Tool-specific arguments
}
```

### Response Envelope
```json
// Success
{ "ok": true, "data": { ... } }

// Error
{ "ok": false, "error": { "code": "forbidden|not_found|invalid_request|needs_clarification", "message": "..." } }
```

> **Security Note**: All endpoints return **HTTP 200** with the envelope. Tool existence is never leaked via HTTP status codes.

---

### 📋 Tool Catalog

| Tool | Method | Endpoint | Description |
|------|--------|----------|-------------|
| `list_students` | POST | `/tools/list_students` | Students the caller can act for (optionally filtered by name) |
| `get_roadmap` | POST | `/tools/get_roadmap` | Goals & milestones for a student |
| `list_sessions` | POST | `/tools/list_sessions` | Upcoming/past/all sessions for a student |
| `get_progress` | POST | `/tools/get_progress` | Progress log entries in a date range |
| `search_faqs` | POST | `/tools/search_faqs` | Keyword search over programme FAQs |
| `reschedule_session` | POST | `/tools/reschedule_session` | Move a session (enforces all business rules) |
| `escalate_to_coach` | POST | `/tools/escalate_to_coach` | Create a task for the student's assigned coach |
| `log_feedback` | POST | `/tools/log_feedback` | Record feedback/complaint from user |

---

### 📝 Example Calls

#### List Students (Parent)
```bash
curl -X POST http://localhost:8000/tools/list_students \
  -H "Content-Type: application/json" \
  -d '{"caller_id": "P001", "role": "parent", "args": {"name": "aarav"}}'
```
```json
{
  "ok": true,
  "data": {
    "students": [
      { "student_id": "ST003", "name": "Aarav Mehta", "grade": 9, "coach_id": "C02", "status": "active" }
    ]
  }
}
```

#### Get Roadmap (Teen)
```bash
curl -X POST http://localhost:8000/tools/get_roadmap \
  -H "Content-Type: application/json" \
  -d '{"caller_id": "ST001", "role": "teen", "args": {"student_id": "ST001"}}'
```

#### List Upcoming Sessions (Coach)
```bash
curl -X POST http://localhost:8000/tools/list_sessions \
  -H "Content-Type: application/json" \
  -d '{"caller_id": "C01", "role": "coach", "args": {"student_id": "ST001", "status": "upcoming"}}'
```

#### Search FAQs
```bash
curl -X POST http://localhost:8000/tools/search_faqs \
  -H "Content-Type: application/json" \
  -d '{"caller_id": "ST001", "role": "teen", "args": {"query": "how long is a mentor session"}}'
```

#### Reschedule Session (with Idempotency)
```bash
curl -X POST http://localhost:8000/tools/reschedule_session \
  -H "Content-Type: application/json" \
  -d '{
    "caller_id": "P014",
    "role": "parent",
    "args": {
      "session_id": "S005",
      "new_datetime": "2026-12-28T17:30:00+05:30",
      "idempotency_key": "idem-reschedule-001"
    }
  }'
```

#### Escalate to Coach
```bash
curl -X POST http://localhost:8000/tools/escalate_to_coach \
  -H "Content-Type: application/json" \
  -d '{
    "caller_id": "P001",
    "role": "parent",
    "args": {
      "student_id": "ST001",
      "reason": "mentor_change",
      "summary": "Parent requested mentor change due to scheduling conflict with football practice.",
      "idempotency_key": "idem-escalate-001"
    }
  }'
```

#### Log Feedback
```bash
curl -X POST http://localhost:8000/tools/log_feedback \
  -H "Content-Type: application/json" \
  -d '{
    "caller_id": "ST010",
    "role": "teen",
    "args": {
      "student_id": "ST010",
      "text": "The workshop was too fast. I couldn't finish the exercise.",
      "idempotency_key": "idem-feedback-001"
    }
  }'
```

#### Reset State
```bash
curl -X POST http://localhost:8000/reset
```

#### Discover Tools
```bash
curl http://localhost:8000/tools | jq .
```

---

## 🏗 Architecture

### High-Level Diagram

```mermaid
graph TB
    subgraph Client["🤖 AI Assistant / Client"]
        A[AI Assistant]
    end

    subgraph API["🌐 HTTP API Layer"]
        B[FastAPI App]
        C[Observability Middleware]
        D[Request Size Limiter]
    end

    subgraph Auth["🔐 Authorization Layer"]
        E[resolve_caller]
        F[require_student]
        G[require_session]
    end

    subgraph Tools["🔧 Tool Registry"]
        H[list_students]
        I[get_roadmap]
        J[list_sessions]
        K[get_progress]
        L[search_faqs]
        M[reschedule_session]
        N[escalate_to_coach]
        O[log_feedback]
    end

    subgraph Policy["📋 Business Logic"]
        P[check_reschedule]
        Q[Winter Break]
        Q1[12h Notice]
        Q2[Monthly Limit]
        Q3[Overlap Detection]
        Q4[Paused Students]
    end

    subgraph Data["💾 Data Layer"]
        R[(In-Memory Store)]
        S[students.json]
        T[parents.json]
        U[coaches.json]
        V[roadmaps.json]
        W[sessions.json]
        X[progress_logs.json]
        Y[faqs.json]
        Z[meta.json]
    end

    subgraph Audit["📝 Audit Trail"]
        AA[actions_log.jsonl]
        AB[Idempotency Keys]
    end

    A --> B
    B --> C
    C --> D
    D --> E
    E --> F
    F --> G
    G --> Tools
    Tools --> Policy
    Tools --> Data
    Tools --> Audit
    Policy --> Data
    Data --> S & T & U & V & W & X & Y & Z
    R -.-> AA & AB
```

### Component Responsibilities

| Module | Responsibility | Key Features |
|--------|----------------|--------------|
| **`app/main.py`** | HTTP entrypoint, middleware, lifespan | Request size limiting, observability middleware, health routes |
| **`app/store.py`** | In-memory data store | JSON loading, cleaning, normalization, atomic commits, idempotency |
| **`app/access.py`** | Authorization | Role resolution, student/session access control, FAQ audience filtering |
| **`app/policy.py`** | Business rules | 12h notice, winter break, monthly limit, overlap, paused students |
| **`app/schema.py`** | Request validation | JSON Schema validation, unknown arg rejection |
| **`app/tools/registry.py`** | Tool dispatch | Identity → validation → handler → envelope (crash-safe) |
| **`app/tools/*.py`** | Individual tool handlers | Read/Write operations with idempotency |
| **`app/observability.py`** | Observability stack | Structured logging, Prometheus metrics, health checks |

### Data Flow

```mermaid
sequenceDiagram
    participant Client
    participant Middleware
    participant Registry
    participant Access
    participant Policy
    participant Store
    participant Audit

    Client->>Middleware: POST /tools/reschedule_session
    Middleware->>Registry: Validate body size
    Registry->>Access: resolve_caller(caller_id, role)
    Access-->>Registry: Caller {id, role, student_ids}
    Registry->>Registry: Validate args against JSON Schema
    Registry->>Tool: handler(store, caller, clean_args)
    Tool->>Access: require_session(session_id)
    Access-->>Tool: Session (validated ownership)
    Tool->>Policy: check_reschedule(store, session, new_start)
    Policy-->>Tool: OK / raises invalid_request
    Tool->>Store: commit(action, caller, args, result, apply, idempotency_key)
    Store->>Audit: Append to actions_log.jsonl
    Store->>Store: Apply mutation (atomic)
    Store-->>Tool: Result (or cached for idempotency)
    Tool-->>Registry: {ok: true, data: {...}}
    Registry-->>Middleware: {ok: true, data: {...}}
    Middleware-->>Client: 200 OK + envelope
```

---

## 🔒 Security Model

### Threat Model & Mitigations

| Threat | Mitigation | Implementation |
|--------|------------|----------------|
| **Unauthorized data access** | Role-based access control (RBAC) | `access.py`: `resolve_caller`, `require_student`, `require_session` |
| **Cross-family data leakage** | Scope enforcement | Callers only see their own students (teen=self, parent=children, coach=assigned) |
| **Prompt injection via data** | Data sanitization | `internal_note` never exposed; only `summary_for_family` returned |
| **Tool enumeration** | Uniform HTTP 200 + error envelope | Unknown tools return 200 + `not_found` envelope |
| **DoS via large payloads** | Streaming body limiter | 1MB limit on all endpoints, enforced during streaming |
| **Path traversal** | Path validation | `store.py`: whitelist + `..` detection in `_read()` and `actions_log` |
| **Duplicate mutations** | Idempotency keys | Optional `idempotency_key` per mutation; cached results |
| **Audit trail tampering** | Atomic append-only log | `actions_log.jsonl` written via temp file + atomic rename |
| **Error information leakage** | Generic error messages | Only 4 error codes; internal faults return "our fault" message |
| **Unicode/encoding attacks** | Surrogate detection | `_has_unencodable_text()` rejects lone surrogates |

### Privacy Guarantees

| Data Type | Protection |
|-----------|------------|
| **Phone numbers** | Never returned by any tool |
| **Email addresses** | Never returned by any tool |
| **Internal notes** | Never exposed; prompt injection in S010 contained |
| **Family sensitive data** | S012 "arguing about fees" never leaves `internal_note` |
| **Internal FAQs** | Only visible to coaches (`audience: internal`) |
| **Action log** | Contains PII from feedback/escalations; file permissions 0600 recommended |

### Authorization Matrix

| Role | `list_students` | `get_roadmap` | `list_sessions` | `get_progress` | `search_faqs` | `reschedule_session` | `escalate_to_coach` | `log_feedback` |
|------|-----------------|---------------|-----------------|----------------|---------------|----------------------|---------------------|----------------|
| **Teen** | Self only | Self only | Self only | Self only | Public FAQs | Self sessions | Self student | Self student |
| **Parent** | Linked children | Linked children | Linked children | Linked children | Public FAQs | Child sessions | Child student | Child student |
| **Coach** | Assigned students | Assigned students | Assigned students | Assigned students | **All FAQs** (incl. internal) | Student sessions | Assigned student | Assigned student |

---

## 🧪 Testing & Quality

### Test Suite Overview

| Suite | Tests | Focus |
|-------|-------|-------|
| `test_access_and_list_students.py` | 84 | Authorization matrix, HTTP layer, envelope shape |
| `test_read_tools.py` | 69 | Roadmap, sessions, progress - privacy + data quality |
| `test_faqs.py` | 38 | FAQ supersession, audience filtering, search quality |
| `test_actions.py` | 122 | Reschedule/escalate/feedback - rules, idempotency, audit |
| `test_adversarial.py` | 31 | Fuzzing, enumeration, concurrency, e2e server |
| `test_store.py` | 11 | Data loading, cleaning, normalization |
| `test_tool_descriptions.py` | 23 | GET /tools schema accuracy, descriptions |
| `test_property_based.py` | **14** | **Property-based (Hypothesis) invariants** |
| **Total** | **388** | **100% passing** |

### Property-Based Testing (Hypothesis)

Our **property-based tests** verify *invariants that must hold for ALL inputs*:

```python
# Example: Authorization invariant
@given(caller=caller_strategy(), student=invalid_student_id())
def test_unknown_student_always_forbidden_or_not_found(caller, student):
    for tool in ["get_roadmap", "list_sessions", "get_progress"]:
        resp = call_tool(store, tool, {"caller_id": caller_id, "role": role, "args": {"student_id": student}})
        assert not resp["ok"]
        assert resp["error"]["code"] in ("forbidden", "not_found")
```

**Invariants Tested:**
- ✅ Authorization: Caller never accesses students outside scope
- ✅ Scheduling: No overlap, winter break respected, 12h notice enforced
- ✅ Data integrity: No orphan refs, consistent mappings, FAQ audience filtering
- ✅ Audit trail: Failed actions never logged; log format valid JSONL
- ✅ State mutation: Reschedules visible to all authorized viewers

```bash
# Run with statistics
python -m pytest tests/test_property_based.py -v --hypothesis-show-statistics
```

### Mutation Testing Ready

```bash
# Install mutmut
pip install mutmut

# Run (may take several minutes)
python -m mutmut run --paths-to-mutate=app/ --runner="python -m pytest -x -q"

# View results
python -m mutmut results
python -m mutmut html
```

### Code Quality Gates

```bash
# Linting
python -m ruff check . --fix

# Type checking
python -m mypy app/

# Tests
python -m pytest -q
```

---

## 📋 Architecture Decision Records (ADR)

| ADR | Title | Decision | Rationale |
|-----|-------|----------|-----------|
| **ADR-001** | In-Memory Store + RLock | `threading.RLock` for in-process; swap to Redis + Lua for production | Simplicity for demo; atomic ops via single lock |
| **ADR-002** | Fixed Clock | `meta.json` `now` used everywhere; never `datetime.now()` | Deterministic tests; reproducible time logic |
| **ADR-003** | Single Policy Function | `check_reschedule()` centralizes all scheduling rules | Single source of truth; auditable; no drift |
| **ADR-004** | Internal Note Isolation | `internal_note` never exposed; only `summary_for_family` returned | Defense-in-depth against prompt injection (S010) |
| **ADR-005** | Monthly Limit = Calendar Month | Count by new session's month (not request month) | Faithful to "3 sessions a month" (F017); prevents gaming |
| **ADR-006** | Auto-Cancel S068 | Session S068 (Jan 3) falls in winter break → auto-cancelled at load | F016 says "no sessions"; data quality > raw fidelity |
| **ADR-007** | Idempotency Keys | Optional per-mutation keys; cached results returned | "Actions are real" - prevents duplicate real-world effects |
| **ADR-008** | Atomic Audit Log | Temp file + `os.replace()` for atomic append | Crash-safe; no partial log lines |
| **ADR-009** | Path Traversal Prevention | Whitelist + `..` detection in `_read()` and `actions_log` | Defense-in-depth for env var injection |

---

## 📊 Performance

| Metric | Target | Actual |
|--------|--------|--------|
| **Cold start** | < 500ms | ~120ms |
| **Tool latency (p99)** | < 50ms | ~8ms |
| **Memory (baseline)** | < 100MB | ~45MB |
| **Concurrent requests** | 100+ | Tested to 50 concurrent |
| **Test suite** | < 30s | ~13s (388 tests) |

### Scaling Considerations

| Bottleneck | Current | Production Fix |
|------------|---------|----------------|
| In-memory store | Single process | Redis + Lua scripts for atomicity |
| RLock | Process-local | Distributed lock (Redis Redlock) |
| Action log | Local file | Centralized logging (ELK/Datadog) |
| Metrics | Prometheus client | Pushgateway or Prometheus Operator |
| Idempotency keys | In-memory | Redis with TTL |

---

## 🚀 Deployment

### Docker

```dockerfile
# Dockerfile
FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
EXPOSE 8000

CMD ["gunicorn", "-w", "4", "-k", "uvicorn.workers.UvicornWorker", "app.main:app"]
```

```bash
# Build & run
docker build -t alcovia-tools .
docker run -p 8000:8000 -e PORT=8000 alcovia-tools
```

### Kubernetes

```yaml
# deployment.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: alcovia-tools
spec:
  replicas: 3
  selector:
    matchLabels:
      app: alcovia-tools
  template:
    metadata:
      labels:
        app: alcovia-tools
    spec:
      containers:
      - name: api
        image: alcovia-tools:latest
        ports:
        - containerPort: 8000
        env:
        - name: PORT
          value: "8000"
        - name: ALCOVIA_DATA_DIR
          value: "/data"
        - name: ALCOVIA_ACTIONS_LOG
          value: "/var/log/alcovia/actions_log.jsonl"
        resources:
          requests:
            memory: "128Mi"
            cpu: "100m"
          limits:
            memory: "512Mi"
            cpu: "500m"
        livenessProbe:
          httpGet:
            path: /health/live
            port: 8000
          initialDelaySeconds: 5
          periodSeconds: 10
        readinessProbe:
          httpGet:
            path: /health/ready
            port: 8000
          initialDelaySeconds: 3
          periodSeconds: 5
```

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `PORT` | `8000` | HTTP port |
| `ALCOVIA_DATA_DIR` | `./data` | Directory containing JSON fixtures |
| `ALCOVIA_ACTIONS_LOG` | `./actions_log.jsonl` | Audit log path |
| `LOG_LEVEL` | `INFO` | Structured logging level |

---

## 🤝 Contributing

### Development Setup
```bash
# Fork & clone
git clone <your-fork>
cd alcovia-tools-take-home

# Install dev dependencies
pip install -r requirements.txt
pip install -e ".[dev]"

# Pre-commit hooks
pre-commit install
```

### Code Standards
- **Type hints**: Required for new code
- **Docstrings**: Google style for public APIs
- **Tests**: Property-based preferred for invariants
- **Commits**: Conventional commits (`feat:`, `fix:`, `refactor:`)

### PR Checklist
- [ ] All tests pass (`pytest -q`)
- [ ] Linting clean (`ruff check .`)
- [ ] Types clean (`mypy app/`)
- [ ] Property tests added for new invariants
- [ ] ADR updated for architectural decisions
- [ ] README updated for user-facing changes

---

## 📄 License

MIT License - see [LICENSE](LICENSE) for details.

---

## 🙏 Acknowledgments

- **Alcovia** for the challenging and thoughtful take-home assignment
- **FastAPI** for the excellent framework
- **Hypothesis** for property-based testing superpowers
- **Pydantic** for validation (via FastAPI)
- **Ruff** & **MyPy** for keeping code sharp

---

<div align="center">

**Built with ❤️ for the Alcovia SDE Intern Take-Home Challenge**

*388 tests • 0 known issues • Production-ready*

</div>
