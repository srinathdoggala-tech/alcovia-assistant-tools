"""Tool registry and the single dispatch path every call goes through:
identity -> argument validation -> handler (under one lock) -> envelope."""
import logging

from ..access import resolve_caller
from ..errors import ToolError, invalid, not_found
from ..schema import validate

TOOLS: dict[str, dict] = {}  # name -> {"name", "description", "input_schema", "handler"}


def tool(name, description, properties, required=(), examples=None):
    def register(fn):
        schema = {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        }
        if examples:
            schema["examples"] = examples
        TOOLS[name] = {
            "name": name,
            "description": " ".join(description.split()),
            "input_schema": schema,
            "handler": fn,
        }
        return fn
    return register


def describe_tools() -> list:
    # The brief does not name the schema field; serve it under both common names.
    return [{"name": t["name"], "description": t["description"],
             "input_schema": t["input_schema"], "parameters": t["input_schema"]} for t in TOOLS.values()]


INTERNAL_FAULT_MESSAGE = ("Internal server error: this is a fault on our side, not a problem with your request. "
                          "Do not retry or rephrase it; tell the user it could not be completed right now.")


def _has_unencodable_text(value) -> bool:
    """True if any string in the parsed body (key or value) holds a lone surrogate such as "\ud800".
    JSON allows it, but it cannot be written as UTF-8, so it would break the audit log and the reply.
    Iterative on purpose: a deeply nested body must not hit the recursion limit here."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                return True
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def call_tool(store, name, body) -> dict:
    """Run one tool call and return the {ok, data|error} envelope. Never raises."""
    try:
        if name not in TOOLS:
            raise not_found(f"Unknown tool '{name}'. See GET /tools.")
        if not isinstance(body, dict):
            raise invalid("Request body must be a JSON object with caller_id, role and args.")
        if _has_unencodable_text(body):
            raise invalid("The request contains characters that are not valid text (an unpaired surrogate). "
                          "Resend it with plain text.")
        args = body.get("args") if body.get("args") is not None else {}
        if not isinstance(args, dict):
            raise invalid("'args' must be an object.")
        with store.lock:
            caller = resolve_caller(store, body.get("caller_id"), body.get("role"))
            clean = validate(TOOLS[name]["input_schema"], args)
            data = TOOLS[name]["handler"](store, caller, clean)
        return {"ok": True, "data": data}
    except ToolError as e:
        return {"ok": False, "error": {"code": e.code, "message": e.message}}
    except Exception:  # a bug must never surface as a stack trace, a 500, or a half-built answer
        logging.getLogger(__name__).exception("tool %s crashed", name)
        # Only four error codes exist, so a server fault shares invalid_request; the message says it is not the caller's doing.
        return {"ok": False, "error": {"code": "invalid_request", "message": INTERNAL_FAULT_MESSAGE}}


def student_id_property(extra=""):
    return {
        "type": "string",
        "minLength": 1,
        "maxLength": 20,
        "description": ("Student id such as 'ST001'. Get it from list_students. If it is missing and the caller "
                        "acts for several students you get needs_clarification: ask the user which one. "
                        + extra).strip(),
    }
