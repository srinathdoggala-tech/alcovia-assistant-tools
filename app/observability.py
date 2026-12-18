"""Production observability: structured JSON logging, Prometheus metrics, and health checks."""

import json
import logging
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from functools import wraps
from typing import Any, TypeVar

from fastapi import APIRouter, HTTPException, Request, Response
from prometheus_client import Counter, Gauge, Histogram, generate_latest
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

# ---------------------------------------------------------------------------
# Structured JSON Logging
# ---------------------------------------------------------------------------

_LOG_RECORD_BUILTIN_KEYS = frozenset(
    {
        "name",
        "msg",
        "args",
        "created",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "thread",
        "threadName",
        "exc_info",
        "exc_text",
        "stack_info",
        "taskName",
    }
)


class JsonFormatter(logging.Formatter):
    """Format log records as single-line JSON for structured logging."""

    def format(self, record: logging.LogRecord) -> str:
        log_data: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "function": record.funcName,
            "line": record.lineno,
        }

        for key, value in record.__dict__.items():
            if key not in _LOG_RECORD_BUILTIN_KEYS:
                log_data[key] = value

        if record.exc_info:
            log_data["exception"] = self.formatException(record.exc_info)

        return json.dumps(log_data, ensure_ascii=False)


def setup_logging(level: str = "INFO") -> logging.Logger:
    """Configure structured JSON logging."""
    obs_logger = logging.getLogger("alcovia")
    obs_logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    obs_logger.handlers.clear()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    obs_logger.addHandler(handler)
    obs_logger.propagate = False
    return obs_logger


# ---------------------------------------------------------------------------
# Prometheus Metrics
# ---------------------------------------------------------------------------

REQUEST_COUNT = Counter(
    "alcovia_requests_total",
    "Total number of HTTP requests",
    ["method", "endpoint", "status"],
)

REQUEST_LATENCY = Histogram(
    "alcovia_request_latency_seconds",
    "HTTP request latency in seconds",
    ["method", "endpoint"],
    buckets=[0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0],
)

TOOL_CALLS = Counter(
    "alcovia_tool_calls_total",
    "Total number of tool calls",
    ["tool", "status"],
)

TOOL_LATENCY = Histogram(
    "alcovia_tool_latency_seconds",
    "Tool execution latency in seconds",
    ["tool"],
    buckets=[0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0],
)

ACTIVE_CALLERS = Gauge(
    "alcovia_active_callers",
    "Number of unique callers in the last 5 minutes",
)

IDEM_HITS = Counter(
    "alcovia_idempotency_hits_total",
    "Number of idempotency key cache hits",
    ["tool"],
)

_CALLER_WINDOW_SECONDS = 300.0
_active_caller_lock = threading.Lock()
_active_caller_last_seen: dict[str, float] = {}


def record_active_caller(caller_key: str, now_ts: float | None = None) -> None:
    """Update the 5-minute active callers gauge."""
    ts = time.monotonic() if now_ts is None else now_ts
    cutoff = ts - _CALLER_WINDOW_SECONDS
    with _active_caller_lock:
        _active_caller_last_seen[caller_key] = ts
        expired = [k for k, last_ts in _active_caller_last_seen.items() if last_ts < cutoff]
        for k in expired:
            del _active_caller_last_seen[k]
        ACTIVE_CALLERS.set(len(_active_caller_last_seen))


def reset_active_callers() -> None:
    """Clear tracked active callers (used on service reset)."""
    with _active_caller_lock:
        _active_caller_last_seen.clear()
        ACTIVE_CALLERS.set(0)


def record_idempotency_hit(tool_name: str) -> None:
    """Increment idempotency hit metric for a known tool."""
    IDEM_HITS.labels(tool=tool_name).inc()


def record_tool_outcome(tool_name: str, ok: bool, duration_seconds: float) -> None:
    """Record tool execution count and latency (bounded to registered tools)."""
    status = "success" if ok else "error"
    TOOL_CALLS.labels(tool=tool_name, status=status).inc()
    TOOL_LATENCY.labels(tool=tool_name).observe(duration_seconds)


def _route_label(request: Request) -> str:
    """Return matched FastAPI route template so unknown paths never explode Prometheus cardinality."""
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else "unmatched"


# ---------------------------------------------------------------------------
# Request Tracking Middleware
# ---------------------------------------------------------------------------


class ObservabilityMiddleware(BaseHTTPMiddleware):
    """Middleware to track bounded-cardinality request metrics and propagate X-Request-ID."""

    def __init__(self, app: ASGIApp, logger: logging.Logger | None = None) -> None:
        super().__init__(app)
        self.logger = logger or logging.getLogger("alcovia")

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        start_time = time.perf_counter()
        request_id = request.headers.get("X-Request-ID") or f"req-{int(time.time() * 1_000_000)}"
        request.state.request_id = request_id

        self.logger.info(
            "Incoming request",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "client": request.client.host if request.client else "unknown",
            },
        )

        try:
            response = await call_next(request)
            duration = time.perf_counter() - start_time
            endpoint = _route_label(request)
            REQUEST_COUNT.labels(
                method=request.method,
                endpoint=endpoint,
                status=str(response.status_code),
            ).inc()
            REQUEST_LATENCY.labels(method=request.method, endpoint=endpoint).observe(duration)

            response.headers["X-Request-ID"] = request_id
            response.headers["X-Response-Time-Ms"] = str(int(duration * 1000))

            self.logger.info(
                "Request completed",
                extra={
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "route": endpoint,
                    "status": response.status_code,
                    "duration_ms": int(duration * 1000),
                },
            )
            return response
        except Exception:
            duration = time.perf_counter() - start_time
            endpoint = _route_label(request)
            REQUEST_COUNT.labels(
                method=request.method,
                endpoint=endpoint,
                status="500",
            ).inc()
            self.logger.exception(
                "Request failed",
                extra={
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "route": endpoint,
                    "duration_ms": int(duration * 1000),
                },
            )
            raise


# ---------------------------------------------------------------------------
# Tool Metrics Decorator
# ---------------------------------------------------------------------------

_ToolCallable = TypeVar("_ToolCallable", bound=Callable[..., dict[str, Any]])


def track_tool_metrics(tool_name: str) -> Callable[[_ToolCallable], _ToolCallable]:
    """Decorator to track tool execution metrics."""

    def decorator(func: _ToolCallable) -> _ToolCallable:
        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
            start = time.perf_counter()
            try:
                result = func(*args, **kwargs)
                status = "success" if result.get("ok") else "error"
                TOOL_CALLS.labels(tool=tool_name, status=status).inc()
                return result
            except Exception:
                TOOL_CALLS.labels(tool=tool_name, status="exception").inc()
                raise
            finally:
                TOOL_LATENCY.labels(tool=tool_name).observe(time.perf_counter() - start)

        return wrapper  # type: ignore[return-value]

    return decorator


# ---------------------------------------------------------------------------
# Health Check & Metrics Router
# ---------------------------------------------------------------------------


def create_health_router(get_store: Callable[[], Any]) -> APIRouter:
    """Create a router with Kubernetes health probes and Prometheus metrics."""
    router = APIRouter(tags=["health"])

    @router.get("/health/live", tags=["health"])
    async def liveness() -> dict[str, str]:
        """Kubernetes liveness probe - returns 200 if process is alive."""
        return {
            "status": "alive",
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }

    @router.get("/health/ready", tags=["health"])
    async def readiness() -> dict[str, Any]:
        """Kubernetes readiness probe - returns 200 if store is initialized and ready."""
        try:
            current_store = get_store()
            if not getattr(current_store, "students", None):
                raise HTTPException(503, "Store not initialized")
            if not getattr(current_store, "sessions", None):
                raise HTTPException(503, "Sessions not loaded")
            return {
                "status": "ready",
                "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "checks": {
                    "students_loaded": len(current_store.students) > 0,
                    "sessions_loaded": len(current_store.sessions) > 0,
                    "faqs_loaded": len(current_store.faqs) > 0,
                },
            }
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(503, f"Readiness check failed: {exc}") from exc

    @router.get("/metrics", tags=["health"])
    async def metrics() -> Response:
        """Prometheus metrics endpoint."""
        return Response(
            content=generate_latest(), media_type="text/plain; version=0.0.4; charset=utf-8"
        )

    return router
