"""A tiny JSON-schema checker. The schemas served by GET /tools are the same ones enforced here,
so what the model reads is what the service does. Supports the subset the tools use."""

import re
from typing import Any

from .errors import invalid


def validate(schema: dict[str, Any], args: dict[str, Any]) -> dict[str, str]:
    """Return cleaned args (null == omitted, strings stripped). Raise invalid_request on any problem."""
    props: dict[str, dict[str, Any]] = schema.get("properties", {})
    unknown = sorted(set(args) - set(props))
    if unknown:
        raise invalid(f"Unknown argument(s): {', '.join(unknown)}. Allowed: {', '.join(props)}.")
    clean: dict[str, str] = {}
    for name, spec in props.items():
        value = args.get(name)
        if value is None:
            continue
        clean[name] = _check(name, spec, value)
    return clean


def _check(name: str, spec: dict[str, Any], value: Any) -> str:
    if spec["type"] != "string" or not isinstance(value, str):
        raise invalid(f"'{name}' must be a string.")
    text = value.strip()
    if "enum" in spec and text not in spec["enum"]:
        raise invalid(f"'{name}' must be one of: {', '.join(spec['enum'])}.")
    if len(text) < spec.get("minLength", 0):
        raise invalid(f"'{name}' must not be empty.")
    if len(text) > spec.get("maxLength", 10**9):
        raise invalid(f"'{name}' is too long (max {spec['maxLength']} characters).")
    if "pattern" in spec and not re.fullmatch(spec["pattern"], text):
        raise invalid(f"'{name}' has the wrong format. {spec.get('description', '')}".strip())
    return text
