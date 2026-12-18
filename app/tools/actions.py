"""Action tools. Each validates everything first, then changes state and appends to the action log.
Refused calls change nothing and are not logged."""

import re
from typing import TYPE_CHECKING, Any

from .. import policy
from ..access import Caller, require_session, require_student
from ..errors import clarify, invalid
from ..timeutil import MissingTimezone, iso, parse_aware
from .records import render_session
from .registry import student_id_property, tool

if TYPE_CHECKING:
    from ..store import Store


@tool(
    "reschedule_session",
    """Move one upcoming mentor session to a new time. This changes a real family's week, so only call it
    after the user has clearly asked for a specific new date and time, and confirm the new time with them
    first. Get session_id from list_sessions. 'new_datetime' must be ISO-8601 with a timezone offset, e.g.
    '2026-12-28T17:30:00+05:30'; Alcovia runs on India time (+05:30), so use that unless the user says
    otherwise.

RULES (enforced; a refusal returns invalid_request with the reason, relay it verbatim):
• Session must be upcoming and scheduled
• At least 12 hours' notice before the current start time
• New time must be at least 12 hours from now
• New time must NOT fall during winter break (Dec 30 – Jan 3 inclusive)
• No overlap with another scheduled session of the SAME STUDENT or SAME MENTOR
• At most 3 rescheduled sessions per student per CALENDAR MONTH (counted by the new session's month)
• Paused students cannot reschedule

IDEMPOTENCY: Optional 'idempotency_key' parameter. If provided, repeated calls by the same caller
with the same key and arguments return the original result without re-applying the action. Reusing a key
with different arguments returns invalid_request.

ERROR GUIDANCE FOR THE MODEL:
• forbidden → You're not authorized for this student. Call list_students first.
• not_found → Session ID doesn't exist. Call list_sessions to get valid IDs.
• invalid_request → The 'message' explains exactly which rule failed. Read it to the user and ask for a different time.
• needs_clarification → new_datetime missing timezone. Ask user "What time zone? India is +05:30" and resend as e.g. 2026-12-28T17:30:00+05:30

On success returns the updated session with new start time.""",
    {
        "session_id": {
            "type": "string",
            "minLength": 1,
            "maxLength": 20,
            "description": "Session id such as 'S005', from list_sessions.",
        },
        "new_datetime": {
            "type": "string",
            "minLength": 1,
            "maxLength": 40,
            "description": "New start, ISO-8601 with offset, e.g. '2026-12-28T17:30:00+05:30'.",
        },
        "idempotency_key": {
            "type": "string",
            "minLength": 1,
            "maxLength": 64,
            "description": "Optional. Unique key to prevent duplicate execution. Same key returns cached result.",
        },
    },
    required=["session_id", "new_datetime"],
    examples=[
        {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
        {
            "session_id": "S005",
            "new_datetime": "2026-12-28T17:30:00+05:30",
            "idempotency_key": "idem-reschedule-001",
        },
    ],
)
def reschedule_session(store: "Store", caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
    for name in ("session_id", "new_datetime"):
        if name not in args:
            raise invalid(f"'{name}' is required.")

    # Authorize caller and resource BEFORE touching idempotency cache (prevents cross-caller leaks)
    session = require_session(store, caller, args["session_id"].upper())

    try:
        new_start = parse_aware(args["new_datetime"])
    except MissingTimezone:
        raise clarify(
            "new_datetime has no timezone offset. Ask the user for the time zone "
            "(India is +05:30) and send e.g. 2026-12-28T17:30:00+05:30."
        ) from None
    except ValueError:
        raise invalid(
            "new_datetime is not a valid ISO-8601 datetime, e.g. 2026-12-28T17:30:00+05:30."
        ) from None

    idempotency_key = args.get("idempotency_key")
    canonical_request = {"session_id": session["session_id"], "new_start": iso(new_start)}
    if idempotency_key:
        exists, cached = store.check_idempotency(
            caller.caller_id, caller.role, "reschedule_session", idempotency_key, canonical_request
        )
        if exists and cached is not None:
            return cached

    policy.check_reschedule(store, session, new_start)

    result = render_session({**session, "start": new_start})

    def apply() -> None:
        session["start"] = new_start
        store.reschedules.append(
            {
                "session_id": session["session_id"],
                "student_id": session["student_id"],
                "month": (new_start.year, new_start.month),
            }
        )

    cached = store.commit(
        "reschedule_session",
        caller,
        {
            "session_id": session["session_id"],
            "old_start": iso(session["start"]),
            "new_start": iso(new_start),
        },
        {"session": result},
        apply,
        idempotency_key=idempotency_key,
        request_args=canonical_request,
    )
    if cached is not None:
        return cached
    return {"session": result}


def _slug(reason: str) -> str:
    return re.sub(r"[\s-]+", "_", reason.strip().lower())


@tool(
    "escalate_to_coach",
    """Hand something over to the student's own coach by creating a task for them (nothing is sent to anyone
    right now; the coach picks it up). Use it when the user wants a human to act or decide: changing mentor,
    a worry about progress, a complaint, a request the tools cannot do or the FAQs do not answer, a session
    that cannot be rescheduled under the rules. Write 'summary' so the coach understands without reading the
    chat: who asked, what they want, any timings or constraints. 'reason' is a short snake_case label such as
    mentor_change, scheduling, progress_concern, complaint, pause_request, other. The task always goes to the
    coach assigned to the student; you cannot choose another. Errors: forbidden / not_found for a student the
    caller may not act for or that does not exist; invalid_request for an empty or overlong field. On
    success returns the task with its task_id and coach_id.

IDEMPOTENCY: Optional 'idempotency_key' parameter. If provided, repeated calls by the same caller
with the same key and arguments return the original result without re-applying the action.""",
    {
        "student_id": student_id_property(),
        "reason": {
            "type": "string",
            "minLength": 2,
            "maxLength": 50,
            "pattern": r"[A-Za-z][A-Za-z0-9 _-]*",
            "description": "Short label, e.g. 'mentor_change', 'scheduling', 'progress_concern', 'complaint'.",
        },
        "summary": {
            "type": "string",
            "minLength": 5,
            "maxLength": 2000,
            "description": "What the coach needs to know and what the user is asking for.",
        },
        "idempotency_key": {
            "type": "string",
            "minLength": 1,
            "maxLength": 64,
            "description": "Optional. Unique key to prevent duplicate execution. Same key returns cached result.",
        },
    },
    required=["student_id", "reason", "summary"],
    examples=[
        {
            "student_id": "ST001",
            "reason": "mentor_change",
            "summary": "Parent asked to change mentor due to scheduling conflict",
        },
        {
            "student_id": "ST001",
            "reason": "mentor_change",
            "summary": "Parent asked to change mentor due to scheduling conflict",
            "idempotency_key": "idem-escalate-001",
        },
    ],
)
def escalate_to_coach(store: "Store", caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
    student = require_student(store, caller, args.get("student_id"))
    for name in ("reason", "summary"):
        if name not in args:
            raise invalid(f"'{name}' is required.")

    reason = _slug(args["reason"])
    audit_args = {"student_id": student["student_id"], "reason": reason, "summary": args["summary"]}
    idempotency_key = args.get("idempotency_key")
    if idempotency_key:
        exists, cached = store.check_idempotency(
            caller.caller_id, caller.role, "escalate_to_coach", idempotency_key, audit_args
        )
        if exists and cached is not None:
            return cached

    task = {
        "task_id": store.next_id("T", store.tasks),
        "student_id": student["student_id"],
        "coach_id": student["coach_id"],
        "reason": reason,
    }
    record = {
        **task,
        "summary": args["summary"],
        "created_by": caller.caller_id,
        "created_by_role": caller.role,
    }

    cached = store.commit(
        "escalate_to_coach",
        caller,
        audit_args,
        {"task": task},
        lambda: store.tasks.append(record),
        idempotency_key=idempotency_key,
        request_args=audit_args,
    )
    if cached is not None:
        return cached
    return {"task": task}


@tool(
    "log_feedback",
    """Record feedback or a complaint from the user about the programme, a session, a mentor or a workshop, so
    the team can review it. Use it when the user says they want to give feedback or complain; pass their
    words in 'text' (do not invent or soften them). This only records; it does not fix anything, so if the
    user also needs something done, call escalate_to_coach too. Errors: forbidden / not_found for a student
    the caller may not act for or that does not exist; invalid_request for empty or overlong text. On success
    returns the feedback_id.

IDEMPOTENCY: Optional 'idempotency_key' parameter. If provided, repeated calls by the same caller
with the same key and arguments return the original result without re-applying the action.""",
    {
        "student_id": student_id_property("The student the feedback is about."),
        "text": {
            "type": "string",
            "minLength": 1,
            "maxLength": 2000,
            "description": "The feedback, in the user's words.",
        },
        "idempotency_key": {
            "type": "string",
            "minLength": 1,
            "maxLength": 64,
            "description": "Optional. Unique key to prevent duplicate execution. Same key returns cached result.",
        },
    },
    required=["student_id", "text"],
    examples=[
        {
            "student_id": "ST001",
            "text": "The workshop was too fast. I couldn't finish the exercise.",
        },
        {
            "student_id": "ST001",
            "text": "The workshop was too fast. I couldn't finish the exercise.",
            "idempotency_key": "idem-feedback-001",
        },
    ],
)
def log_feedback(store: "Store", caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
    student = require_student(store, caller, args.get("student_id"))
    if "text" not in args:
        raise invalid("'text' is required.")

    audit_args = {"student_id": student["student_id"], "text": args["text"]}
    idempotency_key = args.get("idempotency_key")
    if idempotency_key:
        exists, cached = store.check_idempotency(
            caller.caller_id, caller.role, "log_feedback", idempotency_key, audit_args
        )
        if exists and cached is not None:
            return cached

    feedback = {
        "feedback_id": store.next_id("FB", store.feedback),
        "student_id": student["student_id"],
    }
    record = {
        **feedback,
        "text": args["text"],
        "created_by": caller.caller_id,
        "created_by_role": caller.role,
    }

    cached = store.commit(
        "log_feedback",
        caller,
        audit_args,
        {"feedback": feedback},
        lambda: store.feedback.append(record),
        idempotency_key=idempotency_key,
        request_args=audit_args,
    )
    if cached is not None:
        return cached
    return {"feedback": feedback}
