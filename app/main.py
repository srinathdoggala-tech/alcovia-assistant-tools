"""FastAPI entrypoint, streaming body limiter, rate limiting, and DI app factory."""

import hmac
import json
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from . import config
from .store import Store, unique_json_object
from .tools import call_tool, describe_tools

try:
    from .observability import (
        ObservabilityMiddleware,
        create_health_router,
        setup_logging,
    )

    OBSERVABILITY_AVAILABLE = True
    logger = setup_logging(config.LOG_LEVEL)
except ImportError:  # pragma: no cover
    import logging

    OBSERVABILITY_AVAILABLE = False
    logger = logging.getLogger("alcovia")
    logging.basicConfig(level=logging.INFO)

MAX_BODY_BYTES = config.MAX_BODY_BYTES
_RATE_LIMIT_EXEMPT_PATHS = frozenset({"/health/live", "/health/ready", "/metrics"})


class RateLimiter:
    """Thread-safe, bounded-memory sliding-window rate limiter."""

    def __init__(self, requests_per_minute: int = 60, max_buckets: int = 10_000) -> None:
        self.requests_per_minute = requests_per_minute
        self.max_buckets = max_buckets
        self.buckets: OrderedDict[str, list[float]] = OrderedDict()
        self._lock = threading.Lock()

    def is_allowed(self, key: str, now_ts: float | None = None) -> bool:
        now = time.monotonic() if now_ts is None else now_ts
        minute_ago = now - 60.0
        with self._lock:
            timestamps = self.buckets.get(key)
            if timestamps is not None:
                timestamps = [t for t in timestamps if t > minute_ago]
                self.buckets.move_to_end(key)
            else:
                timestamps = []
            if len(timestamps) >= self.requests_per_minute:
                self.buckets[key] = timestamps
                return False
            timestamps.append(now)
            self.buckets[key] = timestamps
            while len(self.buckets) > self.max_buckets:
                self.buckets.popitem(last=False)
            return True

    def reset(self) -> None:
        with self._lock:
            self.buckets.clear()


async def _read_body_limited(request: Request, max_bytes: int = MAX_BODY_BYTES) -> bytes | None:
    """Read request body up to max_bytes while streaming; return None if exceeded."""
    cached = getattr(request.state, "raw_body", None)
    if isinstance(cached, bytes):
        return cached

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                return None
        except ValueError:
            pass

    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > max_bytes:
            return None
        chunks.append(chunk)

    raw = b"".join(chunks)
    request.state.raw_body = raw
    return raw


def _extract_caller_rate_key(client_ip: str, raw_body: bytes | None) -> str | None:
    """Extract per-(ip, caller_id) rate key only when body has a string caller_id."""
    if not raw_body:
        return None
    try:
        parsed = json.loads(raw_body, object_pairs_hook=unique_json_object)
    except (ValueError, RecursionError):
        return None
    if not isinstance(parsed, dict):
        return None
    caller_id = parsed.get("caller_id")
    role = parsed.get("role")
    if isinstance(caller_id, str) and caller_id.strip():
        role_str = role.strip() if isinstance(role, str) else ""
        return f"caller:{client_ip}:{role_str}:{caller_id.strip()}"
    return None


store: Store | None = None


def create_app(
    store_instance: Store | None = None,
    caller_rate_limit: int | None = None,
    ip_rate_limit: int | None = None,
    replay_on_start: bool | None = None,
) -> FastAPI:
    """Build a FastAPI application with clean DI support and zero import-time side effects."""
    caller_limit = config.RATE_LIMIT_PER_MINUTE if caller_rate_limit is None else caller_rate_limit
    ip_limit = config.IP_RATE_LIMIT_PER_MINUTE if ip_rate_limit is None else ip_rate_limit
    should_replay = config.REPLAY_ON_START if replay_on_start is None else replay_on_start

    caller_limiter = RateLimiter(caller_limit)
    ip_limiter = RateLimiter(ip_limit)
    local_store: Store | None = store_instance
    store_init_lock = threading.Lock()

    def get_store() -> Store:
        # Per-app lazy initialization avoids import-time log truncation and cross-app shared state.
        nonlocal local_store
        if local_store is None:
            with store_init_lock:
                if local_store is None:
                    local_store = Store(replay_on_start=should_replay)
        return local_store

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        logger.info("Application starting up")
        get_store()
        yield
        logger.info("Application shutting down")

    application = FastAPI(
        title="Alcovia Assistant Tools API",
        version="1.0.0",
        description=(
            "**Alcovia Assistant Tool Layer** — Eight permission-checked tools for an AI assistant "
            "serving teens, parents, and coaches."
        ),
        contact={"name": "Alcovia Engineering", "email": "engineering@alcovia.example"},
        license_info={"name": "MIT"},
        lifespan=lifespan,
    )
    application.state.get_store = get_store
    application.state.caller_limiter = caller_limiter
    application.state.ip_limiter = ip_limiter

    @application.middleware("http")
    async def body_limit_and_rate_limit_middleware(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        if path in _RATE_LIMIT_EXEMPT_PATHS:
            return await call_next(request)

        raw: bytes | None = b""
        if request.method in ("POST", "PUT", "PATCH"):
            raw = await _read_body_limited(request)
            if raw is None:
                return JSONResponse(
                    {
                        "ok": False,
                        "error": {
                            "code": "invalid_request",
                            "message": f"Request body is too large (max {MAX_BODY_BYTES} bytes).",
                        },
                    },
                    status_code=200,
                )

            client_ip = request.client.host if request.client else "unknown"
            if not ip_limiter.is_allowed(f"ip:{client_ip}"):
                return JSONResponse(
                    {
                        "ok": False,
                        "error": {
                            "code": "invalid_request",
                            "message": f"Rate limit exceeded. Maximum {ip_limiter.requests_per_minute} requests per minute per IP.",
                        },
                    },
                    status_code=200,
                )

            if path.startswith("/tools/"):
                caller_key = _extract_caller_rate_key(client_ip, raw)
                if caller_key is not None and not caller_limiter.is_allowed(caller_key):
                    return JSONResponse(
                        {
                            "ok": False,
                            "error": {
                                "code": "invalid_request",
                                "message": f"Rate limit exceeded. Maximum {caller_limiter.requests_per_minute} requests per minute.",
                            },
                        },
                        status_code=200,
                    )

        return await call_next(request)

    if OBSERVABILITY_AVAILABLE:
        application.add_middleware(ObservabilityMiddleware, logger=logger)
        application.include_router(
            create_health_router(
                get_store,
                get_limits=lambda: {
                    "caller_per_minute": caller_limiter.requests_per_minute,
                    "ip_per_minute": ip_limiter.requests_per_minute,
                    "max_body_bytes": MAX_BODY_BYTES,
                },
            )
        )

    def _resolve_index_html() -> Path:
        if config.has_unsafe_path_input(config.STATIC_DIR):
            raise ValueError(f"Unsafe path traversal in STATIC_DIR: {config.STATIC_DIR}")
        static_root = Path(config.STATIC_DIR).resolve()
        index_path = (static_root / "index.html").resolve()
        if not index_path.is_relative_to(static_root) or not index_path.is_file():
            raise HTTPException(404, "UI assets not found")
        return index_path

    # Fail fast on misconfigured traversal path at app startup while avoiding unused /static mounts.
    if config.has_unsafe_path_input(config.STATIC_DIR):
        raise ValueError(f"Path traversal attempt detected in STATIC_DIR: {config.STATIC_DIR}")

    @application.api_route("/", methods=["GET", "HEAD"], response_class=FileResponse)
    async def root() -> FileResponse:
        """Interactive 3D/2D System Explorer & Live API Console UI."""
        return FileResponse(
            _resolve_index_html(),
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    @application.get("/tools")
    def list_tools() -> list[dict[str, Any]]:
        return describe_tools()

    @application.post("/reset")
    async def reset(request: Request) -> JSONResponse:
        if config.RESET_TOKEN:
            supplied = request.headers.get("X-Reset-Token", "")
            if not hmac.compare_digest(supplied, config.RESET_TOKEN):
                return JSONResponse(
                    {
                        "ok": False,
                        "error": {
                            "code": "forbidden",
                            "message": "Invalid or missing X-Reset-Token.",
                        },
                    },
                    status_code=200,
                )
        raw = await _read_body_limited(request)
        if raw is None:
            return JSONResponse(
                {
                    "ok": False,
                    "error": {
                        "code": "invalid_request",
                        "message": f"Request body is too large (max {MAX_BODY_BYTES} bytes).",
                    },
                },
                status_code=200,
            )
        get_store().reset()
        caller_limiter.reset()
        ip_limiter.reset()
        return JSONResponse({"ok": True, "data": {"reset": True}}, status_code=200)

    @application.post(
        "/tools/{name}",
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["caller_id", "role"],
                            "properties": {
                                "caller_id": {"type": "string", "example": "P001"},
                                "role": {
                                    "type": "string",
                                    "enum": ["teen", "parent", "coach"],
                                    "example": "parent",
                                },
                                "args": {"type": "object", "default": {}, "example": {}},
                            },
                        }
                    }
                },
            }
        },
    )
    async def run_tool(name: str, request: Request) -> JSONResponse:
        raw = await _read_body_limited(request)
        if raw is None:
            error = {
                "code": "invalid_request",
                "message": f"Request body is too large (max {MAX_BODY_BYTES} bytes).",
            }
            return JSONResponse({"ok": False, "error": error}, status_code=200)
        try:
            body = json.loads(raw or b"null", object_pairs_hook=unique_json_object)
        except ValueError as exc:
            if "Duplicate JSON key" in str(exc):
                return JSONResponse(
                    {
                        "ok": False,
                        "error": {
                            "code": "invalid_request",
                            "message": "Request body contains duplicate JSON keys.",
                        },
                    },
                    status_code=200,
                )
            body = None
        except RecursionError:
            body = None

        result = call_tool(get_store(), name, body)
        # Always return 200 with envelope; never leak tool existence via HTTP status
        return JSONResponse(result, status_code=200)

    return application


app = create_app()
