"""Every who-may-see-what rule lives here and nowhere else.

A caller's identity is (caller_id, role). The set of students they may act for is derived from
students.json only, never from anything in the request arguments."""
from dataclasses import dataclass

from .errors import clarify, forbidden, invalid, not_found

ROLES = ("teen", "parent", "coach")


@dataclass(frozen=True)
class Caller:
    caller_id: str
    role: str
    student_ids: tuple  # the students this caller may act for


def resolve_caller(store, caller_id, role) -> Caller:
    if role not in ROLES:
        raise invalid(f"'role' must be one of: {', '.join(ROLES)}.")
    if not isinstance(caller_id, str) or not caller_id.strip():
        raise invalid("'caller_id' is required.")
    caller_id = caller_id.strip()
    students = store.students.values()
    if role == "teen":
        known, mine = caller_id in store.students, [caller_id]
    elif role == "parent":
        known = caller_id in store.parents
        mine = [s["student_id"] for s in students if caller_id in s["parent_ids"]]
    else:
        known = caller_id in store.coaches
        mine = [s["student_id"] for s in students if s["coach_id"] == caller_id]
    if not known:
        raise forbidden(f"'{caller_id}' is not a known {role}.")
    return Caller(caller_id, role, tuple(sorted(mine)))


def require_student(store, caller: Caller, student_id) -> dict:
    """The one gate every student-scoped tool passes through."""
    if student_id is None:
        if len(caller.student_ids) > 1:
            names = ", ".join(f"{i} ({store.students[i]['name']})" for i in caller.student_ids)
            raise clarify(f"Which student? This caller acts for: {names}. Ask the user, then pass student_id.")
        raise invalid("'student_id' is required.")
    student_id = student_id.strip().upper()
    if student_id not in store.students:
        raise not_found(f"No student with id '{student_id}'.")
    if student_id not in caller.student_ids:
        raise forbidden(f"You are not allowed to access student '{student_id}'.")
    return store.students[student_id]


def require_session(store, caller: Caller, session_id) -> dict:
    session = store.sessions.get(session_id)
    if session is None:
        raise not_found(f"No session with id '{session_id}'.")
    if session["student_id"] not in caller.student_ids:
        raise forbidden(f"You are not allowed to access session '{session_id}'.")
    return session


def visible_faq_audiences(caller: Caller) -> tuple:
    """Teens and parents get public FAQs; coaches also get the internal ones."""
    return ("all", "internal") if caller.role == "coach" else ("all",)
