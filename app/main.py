import json
import time
from contextlib import asynccontextmanager
from datetime import datetime
from collections import defaultdict

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse

from .store import Store
from .tools import call_tool, describe_tools

# Try to import observability (optional dependency)
try:
    from .observability import (
        ObservabilityMiddleware,
        setup_logging,
        create_health_router,
    )
    OBSERVABILITY_AVAILABLE = True
    logger = setup_logging("INFO")
except ImportError:
    OBSERVABILITY_AVAILABLE = False
    import logging
    logger = logging.getLogger("alcovia")
    logging.basicConfig(level=logging.INFO)


# Simple in-memory rate limiter (token bucket)
class RateLimiter:
    def __init__(self, requests_per_minute: int = 60):
        self.requests_per_minute = requests_per_minute
        self.buckets = defaultdict(list)

    def is_allowed(self, key: str) -> bool:
        now = time.time()
        minute_ago = now - 60
        # Clean old entries
        self.buckets[key] = [t for t in self.buckets[key] if t > minute_ago]
        if len(self.buckets[key]) < self.requests_per_minute:
            self.buckets[key].append(now)
            return True
        return False


rate_limiter = RateLimiter(requests_per_minute=60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler."""
    logger.info("Application starting up")
    yield
    logger.info("Application shutting down")


app = FastAPI(
    title="Alcovia Assistant Tools API",
    version="1.0.0",
    description="""
**Alcovia Assistant Tool Layer** - Eight tools for an AI assistant serving teens, parents, and coaches.

## Authentication
All tool calls require `caller_id` and `role` (teen/parent/coach) in the request body. The API validates identity against the student/parent/coach directories.

## Error Handling
All endpoints return `{ok: true, data: {...}}` on success or `{ok: false, error: {code, message}}` on failure.
Error codes: `forbidden`, `not_found`, `invalid_request`, `needs_clarification`.

## Idempotency
Mutation tools (`reschedule_session`, `escalate_to_coach`, `log_feedback`) accept optional `idempotency_key` parameter.
Repeated calls with the same key return the cached result without re-executing the action.

## Rate Limiting
All endpoints enforce a 1MB request body limit to prevent DoS.
Rate limited to 60 requests per minute per caller.
""",
    contact={"name": "Alcovia Engineering", "email": "engineering@alcovia.example"},
    license_info={"name": "MIT"},
    lifespan=lifespan,
)

# Initialize store
store = Store()

# Rate limiting middleware
@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    # Extract caller_id for rate limiting
    body = await request.body()
    if body:
        try:
            body_json = json.loads(body)
            caller_id = body_json.get("caller_id", "unknown")
        except Exception:
            caller_id = "unknown"
    else:
        caller_id = "unknown"

    rate_key = f"{caller_id}:{request.url.path}"
    if not rate_limiter.is_allowed(rate_key):
        return JSONResponse(
            {"ok": False, "error": {"code": "invalid_request", "message": "Rate limit exceeded. Maximum 60 requests per minute."}},
            status_code=200
        )

    # Re-create request with body for downstream handlers
    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}
    request._receive = receive

    response = await call_next(request)
    return response


# Add observability middleware if available
if OBSERVABILITY_AVAILABLE:
    try:
        from .observability import ObservabilityMiddleware, setup_logging
        obs_logger = setup_logging("INFO")
        app.add_middleware(ObservabilityMiddleware, logger=obs_logger)
    except ImportError:
        pass

# Initialize store
store = Store()

# Include health router with metrics endpoint
if OBSERVABILITY_AVAILABLE:
    health_router = create_health_router(store)
    app.include_router(health_router)


# Health check endpoints (always available)
@app.get("/health/live", tags=["health"])
async def liveness():
    """Kubernetes liveness probe - returns 200 if process is alive."""
    return {"status": "alive", "timestamp": datetime.utcnow().isoformat() + "Z"}


@app.get("/health/ready", tags=["health"])
async def readiness():
    """Kubernetes readiness probe - returns 200 if ready to serve traffic."""
    try:
        if not hasattr(store, 'students') or not store.students:
            raise HTTPException(503, "Store not initialized")
        if not hasattr(store, 'sessions') or not store.sessions:
            raise HTTPException(503, "Sessions not loaded")
        return {
            "status": "ready",
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "checks": {
                "students_loaded": len(store.students) > 0,
                "sessions_loaded": len(store.sessions) > 0,
                "faqs_loaded": len(store.faqs) > 0,
            }
        }
    except Exception as e:
        raise HTTPException(503, f"Readiness check failed: {str(e)}")


@app.get("/tools")
def list_tools():
    return describe_tools()


@app.post("/reset")
async def reset(request: Request):
    # Apply same body size limit to /reset for DoS protection
    raw = await _read_body(request)
    if raw is None:
        error = {"code": "invalid_request", "message": f"Request body is too large (max {MAX_BODY_BYTES} bytes)."}
        return JSONResponse({"ok": False, "error": error}, status_code=200)
    store.reset()
    return {"ok": True, "data": {"reset": True}}


MAX_BODY_BYTES = 1_000_000  # far above any real call; stops a hostile body from being read into memory


async def _read_body(request: Request):
    """The raw body, or None if it is larger than MAX_BODY_BYTES (checked while streaming, not after)."""
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


@app.post("/tools/{name}")
async def run_tool(name: str, request: Request):
    raw = await _read_body(request)
    if raw is None:
        error = {"code": "invalid_request", "message": f"Request body is too large (max {MAX_BODY_BYTES} bytes)."}
        return JSONResponse({"ok": False, "error": error}, status_code=200)
    try:
        body = json.loads(raw or b"null")
    except (ValueError, RecursionError):  # bad JSON/UTF-8/number, or nesting deeper than Python can parse
        body = None  # call_tool turns a non-object body into invalid_request

    # Propagate request_id to body for tools to use
    request_id = getattr(request.state, "request_id", None)
    if request_id and isinstance(body, dict):
        body["_request_id"] = request_id

    result = call_tool(store, name, body)
    # Always return 200 with envelope; never leak tool existence via HTTP status
    return JSONResponse(result, status_code=200)


MAX_BODY_BYTES = 1_000_000  # far above any real call; stops a hostile body from being read into memory


async def _read_body(request: Request):
    """The raw body, or None if it is larger than MAX_BODY_BYTES (checked while streaming, not after)."""
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)