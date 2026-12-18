"""A tiny JSON-schema checker. The schemas served by GET /tools are the same ones enforced here,
so what the model reads is what the service does. Supports the subset the tools use."""
import re

from .errors import invalid


def validate(schema: dict, args: dict) -> dict:
    """Return cleaned args (null == omitted, strings stripped). Raise invalid_request on any problem."""
    props = schema.get("properties", {})
    unknown = sorted(set(args) - set(props))
    if unknown:
        raise invalid(f"Unknown argument(s): {', '.join(unknown)}. Allowed: {', '.join(props)}.")
    clean = {}
    for name, spec in props.items():
        value = args.get(name)
        if value is None:
            continue
        clean[name] = _check(name, spec, value)
    return clean


def _check(name, spec, value):
    if spec["type"] != "string" or not isinstance(value, str):
        raise invalid(f"'{name}' must be a string.")
    value = value.strip()
    if "enum" in spec and value not in spec["enum"]:
        raise invalid(f"'{name}' must be one of: {', '.join(spec['enum'])}.")
    if len(value) < spec.get("minLength", 0):
        raise invalid(f"'{name}' must not be empty.")
    if len(value) > spec.get("maxLength", 10**9):
        raise invalid(f"'{name}' is too long (max {spec['maxLength']} characters).")
    if "pattern" in spec and not re.fullmatch(spec["pattern"], value):
        raise invalid(f"'{name}' has the wrong format. {spec.get('description', '')}".strip())
    return value
