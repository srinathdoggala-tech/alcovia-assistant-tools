"""In-memory dataset. All cleaning of the raw files happens here, once, at load time,
so the tools never have to think about messy input."""

import hashlib
import json
import os
import tempfile
import threading
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config
from .errors import invalid
from .timeutil import parse_aware, parse_date

try:
    from .observability import record_idempotency_hit, reset_active_callers
except ImportError:  # pragma: no cover

    def record_idempotency_hit(tool_name: str) -> None:
        return None

    def reset_active_callers() -> None:
        return None


# Whitelist of allowed data files to prevent path traversal
_ALLOWED_DATA_FILES = frozenset(
    {
        "meta.json",
        "students.json",
        "parents.json",
        "coaches.json",
        "roadmaps.json",
        "sessions.json",
        "progress_logs.json",
        "faqs.json",
    }
)


def unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject JSON objects containing duplicate keys to prevent key-smuggling."""
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key in JSON object.")
    return obj


def _args_digest(args: dict[str, Any]) -> str:
    canonical = json.dumps(args, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class Store:
    def __init__(
        self,
        data_dir: str | Path | None = None,
        actions_log: str | Path | None = None,
        replay_on_start: bool = False,
    ):
        raw_data_dir = config.DATA_DIR if data_dir is None else data_dir
        raw_actions_log = config.ACTIONS_LOG if actions_log is None else actions_log

        if config.has_unsafe_path_input(raw_data_dir):
            raise ValueError(f"Path traversal attempt detected in data_dir: {raw_data_dir}")
        if config.has_unsafe_path_input(raw_actions_log):
            raise ValueError(f"Path traversal attempt detected in actions_log: {raw_actions_log}")

        self.data_dir = Path(raw_data_dir).resolve()
        self.actions_log = Path(raw_actions_log).resolve()
        self.lock = threading.RLock()
        if replay_on_start and self.actions_log.exists() and self.actions_log.stat().st_size > 0:
            self.replay_actions_log()
        else:
            self.reset()

    # ------------------------------------------------------------------ loading
    def _read(self, name: str) -> Any:
        if name not in _ALLOWED_DATA_FILES or config.has_unsafe_path_input(name):
            raise ValueError(f"Attempted to read unauthorized file: {name}")
        path = (self.data_dir / name).resolve()
        if not path.is_relative_to(self.data_dir):
            raise ValueError(f"Path traversal attempt detected: {name}")
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def _load_clean_state(self) -> None:
        meta = self._read("meta.json")
        self.now: datetime = parse_aware(meta["now"])
        self.students = {s["student_id"]: _clean_student(s) for s in self._read("students.json")}
        self.parents = {p["parent_id"]: p for p in self._read("parents.json")}
        self.coaches = {c["coach_id"]: c for c in self._read("coaches.json")}
        _validate_links(self.students, self.parents, self.coaches)
        self.roadmaps = {r["student_id"]: r for r in self._read("roadmaps.json")}
        self.sessions = _clean_sessions(self._read("sessions.json"), self.now)
        self.progress = _clean_progress(self._read("progress_logs.json"))
        self.faqs = _current_faqs(self._read("faqs.json"))
        self.tasks: list[dict[str, Any]] = []
        self.feedback: list[dict[str, Any]] = []
        self.reschedules: list[dict[str, Any]] = []
        self.idempotency_keys: dict[tuple[str, str, str, str], dict[str, Any]] = {}

    def _truncate_log_atomically(self) -> None:
        self.actions_log.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=self.actions_log.parent, delete=False
            ) as tmp:
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp_path = tmp.name
            os.replace(tmp_path, self.actions_log)
            tmp_path = None
        finally:
            if tmp_path is not None:
                with suppress(OSError):
                    os.unlink(tmp_path)

    def reset(self) -> None:
        """Restore the original dataset and clear the action log."""
        with self.lock:
            self._load_clean_state()
            self._truncate_log_atomically()
            reset_active_callers()

    # ------------------------------------------------------------------ actions
    def next_id(self, prefix: str, items: list[dict[str, Any]]) -> str:
        return f"{prefix}-{len(items) + 1:04d}"

    def check_idempotency(
        self,
        caller_id: str,
        role: str,
        tool_name: str,
        key: str,
        request_args: dict[str, Any] | None = None,
    ) -> tuple[bool, dict[str, Any] | None]:
        """Check if idempotency key exists for this (caller_id, role, tool_name, key).

        Raises invalid_request if reused by the same caller+tool with different arguments.
        """
        scoped_key = (caller_id, role, tool_name, key)
        entry = self.idempotency_keys.get(scoped_key)
        if entry is None:
            return False, None
        if request_args is not None and entry["digest"] != _args_digest(request_args):
            raise invalid(
                "This idempotency_key was already used with different arguments. "
                "Use a new idempotency_key for a new request."
            )
        record_idempotency_hit(tool_name)
        return True, entry["result"]

    def store_idempotency(
        self,
        caller_id: str,
        role: str,
        tool_name: str,
        key: str,
        result: dict[str, Any],
        request_args: dict[str, Any],
    ) -> None:
        """Store caller-scoped, tool-scoped idempotency entry with argument digest."""
        scoped_key = (caller_id, role, tool_name, key)
        self.idempotency_keys[scoped_key] = {
            "action": tool_name,
            "digest": _args_digest(request_args),
            "result": result,
            "timestamp": self.now.isoformat(),
        }

    def commit(
        self,
        action: str,
        caller: Any,
        args: dict[str, Any],
        result: dict[str, Any],
        apply: Any,
        idempotency_key: str | None = None,
        request_args: dict[str, Any] | None = None,
        idempotency_checked: bool = False,
    ) -> dict[str, Any] | None:
        """Write-ahead commit: append + fsync audit log first, then mutate in-memory state."""
        effective_args = args if request_args is None else request_args
        digest: str | None = None
        if idempotency_key:
            digest = _args_digest(effective_args)
            if not idempotency_checked:
                exists, prev_result = self.check_idempotency(
                    caller.caller_id, caller.role, action, idempotency_key, effective_args
                )
                if exists:
                    return prev_result

        self.log_action(
            action,
            caller.caller_id,
            caller.role,
            args,
            result,
            idempotency_key=idempotency_key,
            args_digest=digest,
        )
        apply()

        if idempotency_key:
            self.store_idempotency(
                caller.caller_id, caller.role, action, idempotency_key, result, effective_args
            )
        return None

    def log_action(
        self,
        action: str,
        caller_id: str,
        role: str,
        args: dict[str, Any],
        result: dict[str, Any],
        idempotency_key: str | None = None,
        args_digest: str | None = None,
    ) -> None:
        record: dict[str, Any] = {
            "at": self.now.isoformat(),
            "action": action,
            "caller_id": caller_id,
            "role": role,
            "args": args,
            "result": result,
        }
        if idempotency_key is not None and args_digest is not None:
            record["idempotency"] = {"key": idempotency_key, "digest": args_digest}
        payload = (json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
        fd = os.open(self.actions_log, flags, 0o600)
        with os.fdopen(fd, "ab", buffering=0) as handle:
            offset = handle.tell()
            try:
                written = handle.write(payload)
                if written != len(payload):
                    raise OSError("Incomplete audit log write")
                os.fsync(handle.fileno())
            except OSError:
                with suppress(OSError):
                    handle.truncate(offset)
                raise

    def replay_actions_log(self) -> int:
        """Reload clean fixture state and replay valid actions_log.jsonl records in order."""
        with self.lock:
            self._load_clean_state()
            if not self.actions_log.exists():
                return 0
            raw = self.actions_log.read_text(encoding="utf-8")
            if not raw:
                return 0
            if not raw.endswith("\n"):
                raise ValueError(
                    "Corrupt audit log: missing trailing newline (possible partial write)."
                )
            replayed = 0
            for idx, line in enumerate(raw.splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line, object_pairs_hook=unique_json_object)
                    action = entry["action"]
                    if action == "reschedule_session":
                        sid = entry["args"]["session_id"]
                        new_start = parse_aware(entry["args"]["new_start"])
                        self.sessions[sid]["start"] = new_start
                        self.reschedules.append(
                            {
                                "session_id": sid,
                                "student_id": self.sessions[sid]["student_id"],
                                "month": (new_start.year, new_start.month),
                            }
                        )
                    elif action == "escalate_to_coach":
                        task = entry["result"]["task"]
                        self.tasks.append(
                            {
                                **task,
                                "summary": entry["args"]["summary"],
                                "created_by": entry["caller_id"],
                                "created_by_role": entry["role"],
                            }
                        )
                    elif action == "log_feedback":
                        fb = entry["result"]["feedback"]
                        self.feedback.append(
                            {
                                **fb,
                                "text": entry["args"]["text"],
                                "created_by": entry["caller_id"],
                                "created_by_role": entry["role"],
                            }
                        )
                    else:
                        raise ValueError(f"Unknown action {action!r}")
                    idem = entry.get("idempotency")
                    if idem is not None:
                        if (
                            not isinstance(idem, dict)
                            or not isinstance(idem.get("key"), str)
                            or not idem["key"]
                            or not isinstance(idem.get("digest"), str)
                        ):
                            raise ValueError("Invalid idempotency metadata in audit log record")
                        scoped = (entry["caller_id"], entry["role"], action, idem["key"])
                        self.idempotency_keys[scoped] = {
                            "action": action,
                            "digest": idem["digest"],
                            "result": entry["result"],
                        }
                except Exception as exc:
                    raise ValueError(f"Invalid audit log entry at line {idx}: {exc}") from exc
                replayed += 1
            return replayed


# ---------------------------------------------------------------------- cleaning
def _validate_links(
    students: dict[str, dict[str, Any]],
    parents: dict[str, dict[str, Any]],
    coaches: dict[str, dict[str, Any]],
) -> None:
    """Fail fast if students.json disagrees with parents.json or coaches.json."""
    for pid, parent in parents.items():
        from_parent = set(parent.get("student_ids", ()))
        from_students = {sid for sid, s in students.items() if pid in s["parent_ids"]}
        if from_parent != from_students:
            raise ValueError(
                f"Inconsistent parent links for {pid}: parents.json={sorted(from_parent)} "
                f"vs students.json={sorted(from_students)}"
            )
    for cid, coach in coaches.items():
        from_coach = set(coach.get("student_ids", ()))
        from_students = {sid for sid, s in students.items() if s["coach_id"] == cid}
        if from_coach != from_students:
            raise ValueError(
                f"Inconsistent coach links for {cid}: coaches.json={sorted(from_coach)} "
                f"vs students.json={sorted(from_students)}"
            )
    for sid, student in students.items():
        if student["coach_id"] not in coaches:
            raise ValueError(f"Unknown coach_id {student['coach_id']!r} for student {sid}")
        for pid in student["parent_ids"]:
            if pid not in parents:
                raise ValueError(f"Unknown parent_id {pid!r} for student {sid}")


def _clean_student(s: dict[str, Any]) -> dict[str, Any]:
    s = dict(s)
    name = " ".join(s["name"].split())
    s["name"] = name.title() if name == name.lower() else name  # " aarav khanna" -> "Aarav Khanna"
    return s


def _clean_sessions(raw: list[dict[str, Any]], now: datetime) -> dict[str, dict[str, Any]]:
    sessions: dict[str, dict[str, Any]] = {}
    for s in raw:
        s = dict(s)
        s["start"] = parse_aware(s["start"])  # some rows are UTC ("Z"); render everything in IST
        if s["session_id"] in sessions:
            continue  # S057 appears twice, identically; keep the first
        # A session still marked "scheduled" whose time has passed is a stale status
        # (S006: "Session happened; status not updated in sheet"). It is not upcoming.
        if s["status"] == "scheduled" and s["start"] < now:
            s["status"] = "completed"
        sessions[s["session_id"]] = s
    return sessions


def _clean_progress(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries = []
    for e in raw:
        e = dict(e)
        e["student_id"] = e["student_id"].strip().upper()  # one row has "st003"
        e["date"] = parse_date(e["date"])  # a few rows are DD/MM/YYYY
        entries.append(e)
    entries.sort(key=lambda e: (e["date"], e["log_id"]))
    return entries


def _current_faqs(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Some questions appear twice with different answers (reschedule and refund policy).
    Only the most recently updated version is current; the older one is stale."""
    latest: dict[str, dict[str, Any]] = {}
    for f in raw:
        key = " ".join(f["question"].lower().split())
        if key not in latest or f["updated_at"] > latest[key]["updated_at"]:
            latest[key] = f
    return [f for f in raw if latest[" ".join(f["question"].lower().split())] is f]
