from typing import TYPE_CHECKING, Any

from ..access import Caller
from .registry import tool

if TYPE_CHECKING:
    from ..store import Store


def render_student(s: dict[str, Any]) -> dict[str, Any]:
    """Public view of a student. Phone numbers and parent ids are deliberately left out."""
    return {k: s[k] for k in ("student_id", "name", "grade", "coach_id", "status")}


@tool(
    "list_students",
    """List the students the current user can act for: a teen gets themselves, a parent gets their
    children, a coach gets their assigned students. Call this first whenever you need a student_id,
    or to resolve a name the user mentioned ("my son", "Aarav"). Optional 'name' narrows the list
    (case-insensitive, partial words are fine). It never reveals students outside the caller's scope,
    so an empty list means no match among the caller's own students.""",
    {
        "name": {
            "type": "string",
            "maxLength": 100,
            "description": "Optional name or part of a name to filter by, e.g. 'aarav'.",
        }
    },
    examples=[{"name": "aarav"}, {}],
)
def list_students(store: "Store", caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
    students = [store.students[i] for i in caller.student_ids]
    if "name" in args:
        words = args["name"].casefold().split()
        students = [s for s in students if all(w in s["name"].casefold() for w in words)]
    return {"students": [render_student(s) for s in students]}
