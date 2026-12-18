"""Read tools: roadmap, sessions, progress. They only ever return what the caller may see."""

from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from ..access import Caller, require_student
from ..errors import invalid, not_found
from ..policy import overlaps_winter_break
from ..timeutil import iso
from .registry import student_id_property, tool

if TYPE_CHECKING:
    from ..store import Store

DATE_FORMAT = {"type": "string", "pattern": r"\d{4}-\d{2}-\d{2}"}


# ------------------------------------------------------------------ roadmap
@tool(
    "get_roadmap",
    """Get a student's roadmap: their goals, each with milestones (title, status done / in_progress /
    not_started, due_date). Use it for "what's left on the roadmap?", "what is overdue?" or "how many
    milestones are done?". 'updated_at' says when the roadmap was last edited; recent progress logs can be
    newer, and a milestone that a newer log mentions carries a 'note' quoting it - pass that on to the user
    rather than deciding which source is right. Errors: not_found if the student has no roadmap yet (new students)
    or does not exist; forbidden if the caller may not see this student.""",
    {"student_id": student_id_property()},
    required=["student_id"],
    examples=[{"student_id": "ST001"}],
)
def get_roadmap(store: "Store", caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
    student = require_student(store, caller, args.get("student_id"))
    roadmap = store.roadmaps.get(student["student_id"])
    if roadmap is None:
        raise not_found(f"{student['name']} has no roadmap yet.")
    newer_logs = [
        e
        for e in store.progress
        if e["student_id"] == student["student_id"]
        and e["date"].isoformat() > roadmap["updated_at"]
    ]
    goals = []
    for goal in roadmap["goals"]:
        milestones = []
        for m in goal["milestones"]:
            m = dict(m)
            # Newer logs that mention this milestone are shown as context only. Whether a log agrees with
            # the status is not something string matching can tell, so no claim is made either way.
            mentions = [e for e in newer_logs if m["title"].lower() in e["text"].lower()]
            if mentions:
                quoted = " ".join(
                    f"A progress log from {e['date'].isoformat()} mentions this milestone: "
                    f'"{e["text"]}".'
                    for e in mentions
                )
                m["note"] = f"{quoted} The roadmap was last updated {roadmap['updated_at']}."
            milestones.append(m)
        goals.append({**goal, "milestones": milestones})
    return {
        "student_id": roadmap["student_id"],
        "updated_at": roadmap["updated_at"],
        "goals": goals,
    }


# ----------------------------------------------------------------- sessions
def render_session(s: dict[str, Any]) -> dict[str, Any]:
    """Public view of a session. internal_note is private to staff and is never returned."""
    view: dict[str, Any] = {
        "session_id": s["session_id"],
        "student_id": s["student_id"],
        "type": s["type"],
        "mentor_name": s["mentor_name"],
        "start": iso(s["start"]),
        "duration_min": s["duration_min"],
        "status": s["status"],
        "summary": s["summary_for_family"] or None,
    }
    end = s["start"] + timedelta(minutes=s["duration_min"])
    if s["status"] == "scheduled" and overlaps_winter_break(s["start"], end):
        view["warnings"] = [
            "This session falls in the winter break (30 December to 3 January), when no sessions run "
            "(FAQ F016). Please reschedule it or confirm with your coach before relying on it."
        ]
    return view


@tool(
    "list_sessions",
    """List a student's mentor sessions, earliest first. status='upcoming' = scheduled sessions that have not
    started yet (use for "when is the next session?"); status='past' = sessions already held (use for "what
    did we cover last time?" - 'summary' is the family-facing recap, null if none was written); omit status
    for everything, which also includes cancelled sessions. Times are ISO-8601 in IST. Call this to find a
    session_id before reschedule_session. Errors: forbidden / not_found for a student the caller cannot
    see or that does not exist.""",
    {
        "student_id": student_id_property(),
        "status": {
            "type": "string",
            "enum": ["upcoming", "past"],
            "description": "Optional. 'upcoming' or 'past'. Omit for all sessions.",
        },
    },
    required=["student_id"],
    examples=[
        {"student_id": "ST001", "status": "upcoming"},
        {"student_id": "ST001", "status": "past"},
        {"student_id": "ST001"},
    ],
)
def list_sessions(store: "Store", caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
    student = require_student(store, caller, args.get("student_id"))
    status = args.get("status")
    sessions = [s for s in store.sessions.values() if s["student_id"] == student["student_id"]]
    if status == "upcoming":
        sessions = [s for s in sessions if s["status"] == "scheduled" and s["start"] >= store.now]
    elif status == "past":
        sessions = [s for s in sessions if s["status"] == "completed"]
    sessions.sort(key=lambda s: (s["start"], s["session_id"]))
    return {"sessions": [render_session(s) for s in sessions]}


# ----------------------------------------------------------------- progress
def _parse_day(name: str, value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise invalid(f"'{name}' is not a real calendar date; use YYYY-MM-DD.") from None


@tool(
    "get_progress",
    """Get a student's dated progress log entries (written by their coach after check-ins), earliest first.
    Optional 'from' and 'to' (YYYY-MM-DD, both inclusive) limit the range; omit both for the whole history.
    Use for "how has she been doing lately?" or "what happened in November?". An empty 'entries' list
    means nothing was logged in that range - say so rather than guessing. Errors: invalid_request for a
    malformed date or from later than to; forbidden / not_found for a student the caller cannot see.""",
    {
        "student_id": student_id_property(),
        "from": {**DATE_FORMAT, "description": "Optional first day, inclusive, YYYY-MM-DD."},
        "to": {**DATE_FORMAT, "description": "Optional last day, inclusive, YYYY-MM-DD."},
    },
    required=["student_id"],
    examples=[
        {"student_id": "ST001"},
        {"student_id": "ST001", "from": "2026-11-01", "to": "2026-11-30"},
    ],
)
def get_progress(store: "Store", caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
    student = require_student(store, caller, args.get("student_id"))
    start = _parse_day("from", args["from"]) if "from" in args else None
    end = _parse_day("to", args["to"]) if "to" in args else None
    if start and end and start > end:
        raise invalid("'from' is later than 'to'.")
    entries = [
        e
        for e in store.progress
        if e["student_id"] == student["student_id"]
        and (start is None or e["date"] >= start)
        and (end is None or e["date"] <= end)
    ]
    return {
        "entries": [
            {
                "log_id": e["log_id"],
                "student_id": e["student_id"],
                "date": e["date"].isoformat(),
                "text": e["text"],
            }
            for e in entries
        ]
    }
