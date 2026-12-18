import json
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .store import Store
from .tools import call_tool, describe_tools

# Try to import observability (optional dependency)
try:
    from .observability import (
        ObservabilityMiddleware,
        setup_logging,
        logger as obs_logger,
    )
    OBSERVABILITY_AVAILABLE = True
    logger = setup_logging("INFO")
except ImportError:
    OBSERVABILITY_AVAILABLE = False
    obs_logger = None
    import logging
    logger = logging.getLogger("alcovia")
    logging.basicConfig(level=logging.INFO)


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
""",
    contact={"name": "Alcovia Engineering", "email": "engineering@alcovia.example"},
    license_info={"name": "MIT"},
    lifespan=lifespan,
)

# Initialize store
store = Store()

# Add observability middleware if available
if OBSERVABILITY_AVAILABLE:
    app.add_middleware(
        ObservabilityMiddleware,
        logger=obs_logger
    )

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
            from fastapi import HTTPException
            raise HTTPException(503, "Store not initialized")
        if not hasattr(store, 'sessions') or not store.sessions:
            from fastapi import HTTPException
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
        from fastapi import HTTPException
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
    result = call_tool(store, name, body)
    # Always return 200 with envelope; never leak tool existence via HTTP status
    return JSONResponse(result, status_code=200)
