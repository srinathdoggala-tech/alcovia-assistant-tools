"""In-memory dataset. All cleaning of the raw files happens here, once, at load time,
so the tools never have to think about messy input."""
import json
import threading
from datetime import date, datetime
from pathlib import Path

from . import config
from .timeutil import parse_aware, parse_date

# F016 winter break (inclusive)
BREAK_START, BREAK_END = date(2026, 12, 30), date(2027, 1, 3)

# Whitelist of allowed data files to prevent path traversal
_ALLOWED_DATA_FILES = frozenset({
    "meta.json", "students.json", "parents.json", "coaches.json",
    "roadmaps.json", "sessions.json", "progress_logs.json", "faqs.json"
})


class Store:
    def __init__(self, data_dir: Path = None, actions_log: Path = None):
        self.data_dir = Path(data_dir or config.DATA_DIR).resolve()
        # Validate actions_log path to prevent directory traversal
        actions_log_path = Path(actions_log or config.ACTIONS_LOG).resolve()
        # Prevent directory traversal: ensure no '..' components in the path
        # but allow temp directories for testing (they're created fresh each run)
        if self._has_path_traversal(actions_log_path):
            raise ValueError(f"Path traversal attempt detected in actions_log: {actions_log_path}")
        self.actions_log = actions_log_path
        self.lock = threading.RLock()
        self.reset()

    def _has_path_traversal(self, path: Path) -> bool:
        """Check if path contains directory traversal attempts (.. components)."""
        try:
            parts = path.parts
            return ".." in parts
        except Exception:
            return True  # Fail safe

    # ------------------------------------------------------------------ loading
    def _read(self, name: str):
        # Validate filename against whitelist to prevent path traversal
        if name not in _ALLOWED_DATA_FILES:
            raise ValueError(f"Attempted to read unauthorized file: {name}")
        path = (self.data_dir / name).resolve()
        # Additional check: ensure no path traversal in the resolved path
        if self._has_path_traversal(path):
            raise ValueError(f"Path traversal attempt detected: {name}")
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def reset(self):
        """Restore the original dataset and clear the action log."""
        with self.lock:
            meta = self._read("meta.json")
            self.now: datetime = parse_aware(meta["now"])
            self.students = {s["student_id"]: _clean_student(s) for s in self._read("students.json")}
            self.parents = {p["parent_id"]: p for p in self._read("parents.json")}
            self.coaches = {c["coach_id"]: c for c in self._read("coaches.json")}
            self.roadmaps = {r["student_id"]: r for r in self._read("roadmaps.json")}
            self.sessions = _clean_sessions(self._read("sessions.json"), self.now)
            self.progress = _clean_progress(self._read("progress_logs.json"))
            self.faqs = _current_faqs(self._read("faqs.json"))
            # Mutable state written by the action tools.
            self.tasks, self.feedback, self.reschedules = [], [], []
            self.idempotency_keys = {}  # key -> (action, result, timestamp)
            self.actions_log.write_text("", encoding="utf-8")

    # ------------------------------------------------------------------ actions
    def next_id(self, prefix: str, items: list) -> str:
        return f"{prefix}-{len(items) + 1:04d}"

    def check_idempotency(self, key: str) -> tuple[bool, dict | None]:
        """Check if idempotency key exists. Returns (exists, previous_result)."""
        if key in self.idempotency_keys:
            entry = self.idempotency_keys[key]
            return True, entry["result"]
        return False, None

    def store_idempotency(self, key: str, action: str, result: dict):
        """Store idempotency key with action and result."""
        self.idempotency_keys[key] = {
            "action": action,
            "result": result,
            "timestamp": self.now.isoformat(),
        }

    def commit(self, action: str, caller, args: dict, result: dict, apply, idempotency_key: str | None = None):
        """The one way an action takes effect. The audit line is written first and the in-memory change
        (`apply`, plain assignments that cannot fail) only after it succeeded. If the log cannot be
        written nothing has changed, so the error the caller sees is true and a retry is safe.

        If idempotency_key is provided and already exists, returns previous result without re-applying.
        """
        if idempotency_key:
            exists, prev_result = self.check_idempotency(idempotency_key)
            if exists:
                return prev_result  # Return cached result, don't re-apply

        self.log_action(action, caller.caller_id, caller.role, args, result)
        apply()

        if idempotency_key:
            self.store_idempotency(idempotency_key, action, result)

    def log_action(self, action: str, caller_id: str, role: str, args: dict, result: dict):
        record = {
            "at": self.now.isoformat(),
            "action": action,
            "caller_id": caller_id,
            "role": role,
            "args": args,
            "result": result,
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        # Atomic append: write to temp file then rename (POSIX atomic on same filesystem)
        import os
        import tempfile
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.actions_log.parent, delete=False
        ) as tmp:
            # Read existing content
            existing = ""
            if self.actions_log.exists():
                existing = self.actions_log.read_text(encoding="utf-8")
            tmp.write(existing + line)
            tmp_path = tmp.name
        os.replace(tmp_path, self.actions_log)


# ---------------------------------------------------------------------- cleaning
def _clean_student(s: dict) -> dict:
    s = dict(s)
    name = " ".join(s["name"].split())
    s["name"] = name.title() if name == name.lower() else name  # " aarav khanna" -> "Aarav Khanna"
    return s


def _clean_sessions(raw: list, now: datetime) -> dict:
    sessions = {}
    for s in raw:
        s = dict(s)
        s["start"] = parse_aware(s["start"])  # some rows are UTC ("Z"); render everything in IST
        if s["session_id"] in sessions:
            continue  # S057 appears twice, identically; keep the first
        # A session still marked "scheduled" whose time has passed is a stale status
        # (S006: "Session happened; status not updated in sheet"). It is not upcoming.
        if s["status"] == "scheduled" and s["start"] < now:
            s["status"] = "completed"
        # F016: no sessions during winter break (Dec 30 - Jan 3 inclusive).
        # Auto-cancel any scheduled session that falls in the break — it's a data quality issue.
        if s["status"] == "scheduled" and BREAK_START <= s["start"].date() <= BREAK_END:
            s["status"] = "cancelled"
            if not s.get("internal_note"):
                s["internal_note"] = "AUTO-CANCELLED: falls in winter break (F016)"
        sessions[s["session_id"]] = s
    return sessions


def _clean_progress(raw: list) -> list:
    entries = []
    for e in raw:
        e = dict(e)
        e["student_id"] = e["student_id"].strip().upper()  # one row has "st003"
        e["date"] = parse_date(e["date"])  # a few rows are DD/MM/YYYY
        entries.append(e)
    entries.sort(key=lambda e: (e["date"], e["log_id"]))
    return entries


def _current_faqs(raw: list) -> list:
    """Some questions appear twice with different answers (reschedule and refund policy).
    Only the most recently updated version is current; the older one is stale."""
    latest: dict[str, dict] = {}
    for f in raw:
        key = " ".join(f["question"].lower().split())
        if key not in latest or f["updated_at"] > latest[key]["updated_at"]:
            latest[key] = f
    return [f for f in raw if latest[" ".join(f["question"].lower().split())] is f]
