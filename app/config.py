"""Paths, runtime settings, and path-safety helpers."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("ALCOVIA_DATA_DIR", ROOT / "data"))
ACTIONS_LOG = Path(os.environ.get("ALCOVIA_ACTIONS_LOG", ROOT / "actions_log.jsonl"))

MAX_BODY_BYTES = int(os.environ.get("ALCOVIA_MAX_BODY_BYTES", 1_000_000))
RATE_LIMIT_PER_MINUTE = int(os.environ.get("ALCOVIA_RATE_LIMIT_PER_MINUTE", 600))
IP_RATE_LIMIT_PER_MINUTE = int(os.environ.get("ALCOVIA_IP_RATE_LIMIT_PER_MINUTE", 6000))
REPLAY_ON_START = os.environ.get("ALCOVIA_REPLAY_ON_START", "").strip().lower() in (
    "1",
    "true",
    "yes",
)
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")
RESET_TOKEN = os.environ.get("ALCOVIA_RESET_TOKEN", "")
STATIC_DIR = Path(os.environ.get("ALCOVIA_STATIC_DIR", ROOT / "app" / "static"))


def has_unsafe_path_input(raw_path: str | Path) -> bool:
    """Detect directory traversal ('..') or NUL bytes BEFORE resolving symlinks/segments."""
    try:
        raw_str = os.fspath(raw_path)
    except TypeError:
        return True
    if not raw_str or "\x00" in raw_str:
        return True
    normalized = raw_str.replace("\\", "/")
    return ".." in Path(raw_str).parts or ".." in normalized.split("/")
