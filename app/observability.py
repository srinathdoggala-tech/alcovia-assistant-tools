"""Production-grade observability: structured logging, metrics, health checks."""
import time
import logging
import json
import sys
from datetime import datetime
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional
from functools import wraps

import prometheus_client
from prometheus_client import Counter, Histogram, Gauge, generate_latest
from fastapi import FastAPI, Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

# ---------------------------------------------------------------------------
# Structured JSON Logging
# ---------------------------------------------------------------------------

class JsonFormatter(logging.Formatter):
    """Format log records as JSON for structured logging."""
    
    def format(self, record: logging.LogRecord) -> str:
        log_data = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "function": record.funcName,
            "line": record.lineno,
        }
        
        # Add extra fields if present
        for key, value in record.__dict__.items():
            if key not in ["name", "msg", "args", "created", "filename", "funcName",
                          "levelname", "levelno", "lineno", "module", "msecs",
                          "message", "msg", "name", "pathname", "process",
                          "processName", "relativeCreated", "thread", "threadName",
                          "exc_info", "exc_text", "stack_info"]:
                log_data[key] = value
                
        if record.exc_info:
            log_data["exception"] = self.formatException(record.exc_info)
            
        return json.dumps(log_data, ensure_ascii=False)


def setup_logging(level: str = "INFO") -> logging.Logger:
    """Configure structured JSON logging."""
    logger = logging.getLogger("alcovia")
    logger.setLevel(getattr(logging, level.upper()))
    
    # Clear existing handlers
    logger.handlers.clear()
    
    # Console handler with JSON formatter
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    
    # Prevent propagation to root logger
    logger.propagate = False
    
    return logger


# ---------------------------------------------------------------------------
# Prometheus Metrics
# ---------------------------------------------------------------------------

# Request metrics
REQUEST_COUNT = Counter(
    "alcovia_requests_total",
    "Total number of HTTP requests",
    ["method", "endpoint", "status"]
)

REQUEST_LATENCY = Histogram(
    "alcovia_request_latency_seconds",
    "HTTP request latency in seconds",
    ["method", "endpoint"],
    buckets=[0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0]
)

# Tool-specific metrics
TOOL_CALLS = Counter(
    "alcovia_tool_calls_total",
    "Total number of tool calls",
    ["tool", "status"]
)

TOOL_LATENCY = Histogram(
    "alcovia_tool_latency_seconds",
    "Tool execution latency in seconds",
    ["tool"],
    buckets=[0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0]
)

# Business metrics
ACTIVE_CALLERS = Gauge(
    "alcovia_active_callers",
    "Number of unique callers in the last 5 minutes"
)

IDEM_HITS = Counter(
    "alcovia_idempotency_hits_total",
    "Number of idempotency key cache hits",
    ["tool"]
)

# ---------------------------------------------------------------------------
# Request Tracking Middleware
# ---------------------------------------------------------------------------

class ObservabilityMiddleware(BaseHTTPMiddleware):
    """Middleware to track request metrics and add request IDs."""
    
    def __init__(self, app: FastAPI, logger: Optional[logging.Logger] = None):
        super().__init__(app)
        self.logger = logger or logging.getLogger("alcovia")
        
    async def dispatch(self, request: Request, call_next):
        start_time = time.perf_counter()
        request_id = request.headers.get("X-Request-ID", f"req-{int(time.time() * 1000000)}")
        
        # Add request ID to request state for downstream use
        request.state.request_id = request_id
        
        # Log incoming request
        self.logger.info(
            "Incoming request",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "client": request.client.host if request.client else "unknown",
            }
        )
        
        try:
            response = await call_next(request)
            
            # Record metrics
            duration = time.perf_counter() - start_time
            REQUEST_COUNT.labels(
                method=request.method,
                endpoint=request.url.path,
                status=response.status_code
            ).inc()
            REQUEST_LATENCY.labels(
                method=request.method,
                endpoint=request.url.path
            ).observe(duration)
            
            # Add response headers
            response.headers["X-Request-ID"] = request_id
            response.headers["X-Response-Time-Ms"] = str(int(duration * 1000))
            
            # Log response
            self.logger.info(
                "Request completed",
                extra={
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "duration_ms": int(duration * 1000),
                }
            )
            
            return response
            
        except Exception as e:
            # Record error metrics
            duration = time.perf_counter() - start_time
            REQUEST_COUNT.labels(
                method=request.method,
                endpoint=request.url.path,
                status=500
            ).inc()
            
            self.logger.exception(
                "Request failed",
                extra={
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "duration_ms": int(duration * 1000),
                }
            )
            raise


# ---------------------------------------------------------------------------
# Tool Metrics Decorator
# ---------------------------------------------------------------------------

def track_tool_metrics(tool_name: str):
    """Decorator to track tool execution metrics."""
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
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
        return wrapper
    return decorator


# ---------------------------------------------------------------------------
# Health Check Endpoint
# ---------------------------------------------------------------------------

def create_health_router(store_instance):
    """Create a router with health check endpoints."""
    from fastapi import APIRouter, HTTPException
    
    router = APIRouter(tags=["health"])
    _store = store_instance  # Capture store instance
    
    @router.get("/health/live", tags=["health"])
    async def liveness():
        """Kubernetes liveness probe - returns 200 if process is alive."""
        return {"status": "alive", "timestamp": datetime.utcnow().isoformat() + "Z"}
    
    @router.get("/health/ready", tags=["health"])
    async def readiness():
        """Kubernetes readiness probe - returns 200 if ready to serve traffic."""
        # Check if store is initialized and data is loaded
        try:
            # Quick sanity checks
            if not hasattr(_store, 'students') or not _store.students:
                raise HTTPException(503, "Store not initialized")
            if not hasattr(_store, 'sessions') or not _store.sessions:
                raise HTTPException(503, "Sessions not loaded")
            return {
                "status": "ready",
                "timestamp": datetime.utcnow().isoformat() + "Z",
                "checks": {
                    "students_loaded": len(_store.students) > 0,
                    "sessions_loaded": len(_store.sessions) > 0,
                    "faqs_loaded": len(_store.faqs) > 0,
                }
            }
        except Exception as e:
            raise HTTPException(503, f"Readiness check failed: {str(e)}")
    
    @router.get("/metrics", tags=["health"])
    async def metrics():
        """Prometheus metrics endpoint."""
        return Response(content=generate_latest(), media_type="text/plain")
    
    return router
