"""Paths and the one clock the service is allowed to use."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("ALCOVIA_DATA_DIR", ROOT / "data"))
ACTIONS_LOG = Path(os.environ.get("ALCOVIA_ACTIONS_LOG", ROOT / "actions_log.jsonl"))
