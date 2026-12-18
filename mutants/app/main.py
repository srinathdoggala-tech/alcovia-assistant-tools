import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .store import Store
from .tools import call_tool, describe_tools

app = FastAPI(title="Alcovia assistant tools")
store = Store()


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
