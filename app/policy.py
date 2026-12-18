"""Programme rules for rescheduling, in one place. Sources: FAQ F017 (current reschedule policy)
and F016 (winter break)."""

from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from .errors import invalid
from .timeutil import IST

if TYPE_CHECKING:
    from .store import Store

MIN_NOTICE = timedelta(hours=12)  # F017: "at least 12 hours' notice"
MAX_RESCHEDULES_PER_MONTH = 3  # F017: "up to 3 sessions a month" (distinct sessions per student)
BREAK_START, BREAK_END = date(2026, 12, 30), date(2027, 1, 3)  # F016, inclusive

BREAK_START_DT = datetime.combine(BREAK_START, time.min, tzinfo=IST)
BREAK_END_EXCLUSIVE_DT = datetime.combine(BREAK_END + timedelta(days=1), time.min, tzinfo=IST)


def _overlaps(start_a: datetime, end_a: datetime, start_b: datetime, end_b: datetime) -> bool:
    return start_a < end_b and start_b < end_a


def overlaps_winter_break(start: datetime, end: datetime) -> bool:
    """True if [start, end) overlaps the inclusive winter break [Dec 30 00:00, Jan 4 00:00) IST."""
    return _overlaps(start, end, BREAK_START_DT, BREAK_END_EXCLUSIVE_DT)


def check_reschedule(store: "Store", session: dict[str, Any], new_start: datetime) -> None:
    """Raise invalid_request (with the reason in plain words) if this move must not happen."""
    student = store.students[session["student_id"]]
    length = timedelta(minutes=session["duration_min"])
    try:
        new_end = new_start + length
    except OverflowError:  # a start at the very end of the supported years
        raise invalid("new_datetime is outside the supported range.") from None

    if student["status"] != "active":
        raise invalid(
            f"{student['name']}'s programme is {student['status']}; sessions cannot be moved. Ask the coach."
        )
    if session["status"] != "scheduled":
        raise invalid(
            f"Session {session['session_id']} is {session['status']}; only upcoming scheduled "
            "sessions can be moved."
        )
    if session["start"] < store.now:
        raise invalid(
            f"Session {session['session_id']} has already taken place; only upcoming sessions can be moved."
        )
    if new_start == session["start"]:
        raise invalid("The new time is the same as the current time; nothing to change.")
    if session["start"] - store.now < MIN_NOTICE:
        raise invalid(
            "Sessions need at least 12 hours' notice to be rescheduled, and this one starts in less "
            "than 12 hours. Suggest the user contacts their coach."
        )
    if new_start - store.now < MIN_NOTICE:
        raise invalid("The new time must be at least 12 hours from now.")
    if overlaps_winter_break(new_start, new_end):
        raise invalid(
            "There are no sessions from 30 December to 3 January (winter break). Pick another date."
        )

    # Monthly limit counted by the NEW session's calendar month (F017: "3 sessions a month")
    new_month = (new_start.year, new_start.month)
    moved = {
        r["session_id"]
        for r in store.reschedules
        if r["student_id"] == student["student_id"] and r["month"] == new_month
    }
    if session["session_id"] not in moved and len(moved) >= MAX_RESCHEDULES_PER_MONTH:
        raise invalid(
            f"{student['name']} has already rescheduled {MAX_RESCHEDULES_PER_MONTH} sessions in "
            f"{new_start.strftime('%B %Y')}, which is the limit. Suggest the user contacts their coach."
        )

    for other in store.sessions.values():
        if other["session_id"] == session["session_id"] or other["status"] != "scheduled":
            continue
        if (
            other["student_id"] != session["student_id"]
            and other["mentor_id"] != session["mentor_id"]
        ):
            continue
        if _overlaps(
            new_start,
            new_end,
            other["start"],
            other["start"] + timedelta(minutes=other["duration_min"]),
        ):
            who = (
                "the student"
                if other["student_id"] == session["student_id"]
                else f"{session['mentor_name']}"
            )
            raise invalid(
                f"That time clashes with another session for {who}. Pick a different time."
            )
