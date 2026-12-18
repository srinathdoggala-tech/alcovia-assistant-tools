# Deployment, Operations, & Quality Guide

## Docker

Build and run the hardened non-root container image:

```bash
docker build -t alcovia-tools:latest .
docker run -d --name alcovia-tools -p 8000:8000 \
  -e LOG_LEVEL=INFO \
  -v alcovia_logs:/var/lib/alcovia \
  alcovia-tools:latest
```

Verify probes:

```bash
curl -sf http://127.0.0.1:8000/health/live
curl -sf http://127.0.0.1:8000/health/ready
curl -sf http://127.0.0.1:8000/metrics | head -n 20
```

---

## Kubernetes Manifest Example

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: alcovia-tools
spec:
  replicas: 1  # In-memory store with file journal; externalize to Redis/Postgres before multi-replica scaling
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
              value: "/app/data"
            - name: ALCOVIA_ACTIONS_LOG
              value: "/var/lib/alcovia/actions_log.jsonl"
            - name: LOG_LEVEL
              value: "INFO"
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

---

## Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `PORT` | `8000` | HTTP server port (`python -m app`) |
| `ALCOVIA_DATA_DIR` | `./data` | Fixture JSON directory (validated against `..` and `\x00`) |
| `ALCOVIA_ACTIONS_LOG` | `./actions_log.jsonl` | Append-only write-ahead JSONL audit log path |
| `ALCOVIA_MAX_BODY_BYTES` | `1000000` | Max streamed request body size in bytes |
| `ALCOVIA_RATE_LIMIT_PER_MINUTE` | `600` | Sliding-window limit per `(client_ip, role, caller_id)` on `POST /tools/*` |
| `ALCOVIA_IP_RATE_LIMIT_PER_MINUTE` | `6000` | Global per-IP sliding-window ceiling on write methods (`POST`/`PUT`/`PATCH`) |
| `ALCOVIA_REPLAY_ON_START` | `false` | Set `1`/`true`/`yes` to replay existing `actions_log.jsonl` on startup instead of resetting clean |
| `ALCOVIA_RESET_TOKEN` | `""` (disabled) | Optional shared secret required in `X-Reset-Token` header on `POST /reset` |
| `LOG_LEVEL` | `INFO` | Structured JSON log level |

---

## Prometheus Metrics

| Metric | Labels | Description |
|---|---|---|
| `alcovia_requests_total` | `method`, `endpoint`, `status` | HTTP request counter (`endpoint` uses matched route template or `"unmatched"`) |
| `alcovia_request_latency_seconds` | `method`, `endpoint` | HTTP latency histogram |
| `alcovia_tool_calls_total` | `tool`, `status` | Execution counter across the 8 registered tools (`success`/`error`) |
| `alcovia_tool_latency_seconds` | `tool` | Tool handler latency histogram |
| `alcovia_active_callers` | — | Unique authenticated callers active in the last 5 minutes |
| `alcovia_idempotency_hits_total` | `tool` | Scoped idempotency cache replay count |

---

## Quality & Mutation Testing

```bash
ruff check .
ruff format --check .
mypy app/
pytest -q
# Optional mutation testing (POSIX os.fork; run inside Linux/WSL/Docker on Windows):
docker run --rm -v ${PWD}:/work -w /work python:3.11-slim bash -c "pip install -e '.[dev]' mutmut && mutmut run --paths-to-mutate=app/ && mutmut results"
```
