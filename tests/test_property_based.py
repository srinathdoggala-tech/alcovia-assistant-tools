"""Property-based tests using Hypothesis - tests invariants that must ALWAYS hold."""

import atexit
import json
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.strategies import composite

from app.access import resolve_caller
from app.policy import BREAK_END, BREAK_START, overlaps_winter_break
from app.store import Store as AppStore
from app.timeutil import IST, iso
from app.tools import call_tool

# Dedicated temporary backing file for read-only property exploration so importing
# or sampling never mutates the repository's default actions_log path.
_PROBE_DIR = tempfile.TemporaryDirectory(prefix="alcovia_prop_")
atexit.register(_PROBE_DIR.cleanup)
_READ_STORE = AppStore(actions_log=Path(_PROBE_DIR.name) / "read_actions.jsonl")


def _fresh_store(tmpdir: str) -> AppStore:
    return AppStore(actions_log=Path(tmpdir) / "actions_log.jsonl")


# ---------------------------------------------------------------------------
# Strategy definitions
# ---------------------------------------------------------------------------


@composite
def caller_strategy(draw):
    """Generate valid (caller_id, role) pairs that exist in the data."""
    valid = (
        [(sid, "teen") for sid in _READ_STORE.students]
        + [(pid, "parent") for pid in _READ_STORE.parents]
        + [(cid, "coach") for cid in _READ_STORE.coaches]
    )
    return draw(st.sampled_from(valid))


@composite
def valid_student_for_caller(draw, caller_id, role):
    """Generate a student_id that the caller is authorized to access."""
    if role == "teen":
        return draw(st.just(caller_id))
    if role == "parent":
        students = [
            s["student_id"] for s in _READ_STORE.students.values() if caller_id in s["parent_ids"]
        ]
        return draw(st.sampled_from(students))
    students = [
        s["student_id"] for s in _READ_STORE.students.values() if s["coach_id"] == caller_id
    ]
    return draw(st.sampled_from(students))


@composite
def invalid_student_id(draw):
    """Generate student IDs that don't exist."""
    return draw(
        st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Nd")), min_size=4, max_size=10
        ).filter(lambda x: not x.startswith("ST"))
    )


# ---------------------------------------------------------------------------
# Property 1: Authorization Invariants
# ---------------------------------------------------------------------------


class TestAuthorizationProperties:
    """Authorization rules that must hold for ALL inputs."""

    @settings(max_examples=200, deadline=None)
    @given(caller=caller_strategy())
    def test_caller_always_gets_consistent_scope(self, caller):
        """Same caller always gets same student set."""
        caller_id, role = caller
        r1 = call_tool(
            _READ_STORE, "list_students", {"caller_id": caller_id, "role": role, "args": {}}
        )
        r2 = call_tool(
            _READ_STORE, "list_students", {"caller_id": caller_id, "role": role, "args": {}}
        )
        assert r1 == r2, "Caller scope must be deterministic"

    @settings(max_examples=200, deadline=None)
    @given(caller=caller_strategy(), student=invalid_student_id())
    def test_unknown_student_always_forbidden_or_not_found(self, caller, student):
        """Unknown student IDs never succeed."""
        caller_id, role = caller
        for tool in ["get_roadmap", "list_sessions", "get_progress"]:
            resp = call_tool(
                _READ_STORE,
                tool,
                {"caller_id": caller_id, "role": role, "args": {"student_id": student}},
            )
            assert not resp["ok"], f"{tool} should fail for unknown student"
            assert resp["error"]["code"] in ("forbidden", "not_found")

    @settings(max_examples=200, deadline=None)
    @given(caller=caller_strategy())
    def test_cannot_access_other_family_students(self, caller):
        """Caller can never access students outside their scope."""
        caller_id, role = caller
        resp = call_tool(
            _READ_STORE, "list_students", {"caller_id": caller_id, "role": role, "args": {}}
        )
        allowed = {s["student_id"] for s in resp["data"]["students"]}
        all_students = set(_READ_STORE.students.keys())
        forbidden_ids = all_students - allowed

        for sid in forbidden_ids:
            resp = call_tool(
                _READ_STORE,
                "get_roadmap",
                {"caller_id": caller_id, "role": role, "args": {"student_id": sid}},
            )
            assert not resp["ok"]
            assert resp["error"]["code"] == "forbidden", f"{caller_id} accessed {sid}"


# ---------------------------------------------------------------------------
# Property 2: Scheduling Policy Invariants
# ---------------------------------------------------------------------------


def _eligible_active_session(store: AppStore, caller_id: str, role: str) -> dict | None:
    resolved = resolve_caller(store, caller_id, role)
    for s in store.sessions.values():
        if s["student_id"] not in resolved.student_ids:
            continue
        if store.students[s["student_id"]]["status"] != "active":
            continue
        if s["status"] == "scheduled" and s["start"] >= store.now + timedelta(hours=12):
            return s
    return None


class TestSchedulingProperties:
    """Scheduling rules that must hold for ALL valid reschedule attempts."""

    @settings(max_examples=100, deadline=None)
    @given(caller=caller_strategy())
    def test_reschedule_never_creates_overlap(self, caller):
        """Reschedule never creates overlapping sessions for same student or mentor."""
        caller_id, role = caller
        with tempfile.TemporaryDirectory() as tmpdir:
            store = _fresh_store(tmpdir)
            resolved = resolve_caller(store, caller_id, role)
            own_sessions = [
                s
                for s in store.sessions.values()
                if s["status"] == "scheduled"
                and s["start"] >= store.now
                and s["student_id"] in resolved.student_ids
            ]
            for session in own_sessions[:4]:
                student_id = session["student_id"]
                mentor_id = session["mentor_id"]
                for other in store.sessions.values():
                    if (
                        other["session_id"] == session["session_id"]
                        or other["status"] != "scheduled"
                    ):
                        continue
                    if other["student_id"] != student_id and other["mentor_id"] != mentor_id:
                        continue
                    resp = call_tool(
                        store,
                        "reschedule_session",
                        {
                            "caller_id": caller_id,
                            "role": role,
                            "args": {
                                "session_id": session["session_id"],
                                "new_datetime": other["start"].isoformat(),
                            },
                        },
                    )
                    assert not resp["ok"], "Overlapping reschedule should fail"
                    assert resp["error"]["code"] == "invalid_request"

    @settings(max_examples=100, deadline=None)
    @given(
        caller=caller_strategy(),
        day_offset=st.integers(min_value=-1, max_value=(BREAK_END - BREAK_START).days),
        hour=st.sampled_from([0, 14, 23]),
    )
    def test_winter_break_never_violated(self, caller, day_offset, hour):
        """No reschedule can land in or cross into winter break (Dec 30 - Jan 3 IST)."""
        caller_id, role = caller
        with tempfile.TemporaryDirectory() as tmpdir:
            store = _fresh_store(tmpdir)
            session = _eligible_active_session(store, caller_id, role)
            if session is None:
                return

            break_day = BREAK_START + timedelta(days=day_offset)
            minute = 30 if day_offset == -1 else 0
            hour_adj = 23 if day_offset == -1 else hour
            test_time = datetime(
                break_day.year, break_day.month, break_day.day, hour_adj, minute, tzinfo=IST
            )
            test_end = test_time + timedelta(minutes=session["duration_min"])
            if not overlaps_winter_break(test_time, test_end):
                return

            resp = call_tool(
                store,
                "reschedule_session",
                {
                    "caller_id": caller_id,
                    "role": role,
                    "args": {
                        "session_id": session["session_id"],
                        "new_datetime": iso(test_time),
                    },
                },
            )
            assert not resp["ok"], f"Break slot {iso(test_time)} unexpectedly allowed"
            assert resp["error"]["code"] == "invalid_request"

    @settings(max_examples=100, deadline=None)
    @given(caller=caller_strategy(), offset_hours=st.integers(min_value=-24, max_value=11))
    def test_bidirectional_12h_notice_invariant(self, caller, offset_hours):
        """No reschedule can move a session to a time less than 12 hours from store.now."""
        caller_id, role = caller
        with tempfile.TemporaryDirectory() as tmpdir:
            store = _fresh_store(tmpdir)
            session = _eligible_active_session(store, caller_id, role)
            if session is None:
                return

            target = store.now + timedelta(hours=offset_hours, minutes=30)
            resp = call_tool(
                store,
                "reschedule_session",
                {
                    "caller_id": caller_id,
                    "role": role,
                    "args": {
                        "session_id": session["session_id"],
                        "new_datetime": iso(target),
                    },
                },
            )
            assert not resp["ok"], f"Sub-12h notice slot {iso(target)} should be rejected"
            assert resp["error"]["code"] == "invalid_request"


# ---------------------------------------------------------------------------
# Property 3: Data Integrity Invariants
# ---------------------------------------------------------------------------


class TestDataIntegrityProperties:
    """Data integrity rules that must hold."""

    def test_no_duplicate_session_ids(self):
        """No duplicate session IDs in store."""
        ids = list(_READ_STORE.sessions.keys())
        assert len(ids) == len(set(ids)), "Duplicate session IDs found"

    def test_all_progress_students_exist(self):
        """Every progress log references a valid student."""
        for entry in _READ_STORE.progress:
            assert entry["student_id"] in _READ_STORE.students, (
                f"Progress entry {entry['log_id']} references unknown student {entry['student_id']}"
            )

    def test_all_sessions_reference_valid_students(self):
        """Every session references a valid student."""
        for session in _READ_STORE.sessions.values():
            assert session["student_id"] in _READ_STORE.students, (
                f"Session {session['session_id']} references unknown student {session['student_id']}"
            )

    def test_coach_student_mapping_consistent(self):
        """Every student's coach exists and has that student."""
        for student in _READ_STORE.students.values():
            assert student["coach_id"] in _READ_STORE.coaches, (
                f"Student {student['student_id']} has unknown coach {student['coach_id']}"
            )
            assert (
                student["student_id"] in _READ_STORE.coaches[student["coach_id"]]["student_ids"]
            ), f"Coach {student['coach_id']} doesn't list student {student['student_id']}"

    def test_parent_student_mapping_consistent(self):
        """Every student's parents exist and list that student."""
        for student in _READ_STORE.students.values():
            for pid in student["parent_ids"]:
                assert pid in _READ_STORE.parents, (
                    f"Student {student['student_id']} has unknown parent {pid}"
                )
                assert student["student_id"] in _READ_STORE.parents[pid]["student_ids"], (
                    f"Parent {pid} doesn't list student {student['student_id']}"
                )

    def test_faq_audience_filtering_correct(self):
        """Internal FAQs only visible to coaches."""
        internal_faqs = [f for f in _READ_STORE.faqs if f["audience"] == "internal"]

        for caller_id, role in [("ST001", "teen"), ("P001", "parent")]:
            for faq in internal_faqs:
                resp = call_tool(
                    _READ_STORE,
                    "search_faqs",
                    {"caller_id": caller_id, "role": role, "args": {"query": faq["question"]}},
                )
                if resp["ok"]:
                    returned_ids = {r["faq_id"] for r in resp["data"]["results"]}
                    assert faq["faq_id"] not in returned_ids, (
                        f"{role} {caller_id} saw internal FAQ {faq['faq_id']}"
                    )

        for faq in internal_faqs:
            resp = call_tool(
                _READ_STORE,
                "search_faqs",
                {"caller_id": "C01", "role": "coach", "args": {"query": faq["question"]}},
            )
            if resp["ok"]:
                returned_ids = {r["faq_id"] for r in resp["data"]["results"]}
                assert faq["faq_id"] in returned_ids, (
                    f"Coach C01 couldn't see internal FAQ {faq['faq_id']}"
                )


# ---------------------------------------------------------------------------
# Property 4: Action Log & Idempotency Invariants
# ---------------------------------------------------------------------------


class TestActionLogProperties:
    """Action log and idempotency integrity invariants."""

    @settings(max_examples=50, deadline=None)
    @given(caller=caller_strategy())
    def test_failed_actions_never_logged(self, caller):
        """Failed reschedules/escalations/feedback never appear in log."""
        caller_id, role = caller
        with tempfile.TemporaryDirectory() as tmpdir:
            store = _fresh_store(tmpdir)
            initial_log_lines = (
                len(store.actions_log.read_text(encoding="utf-8").strip().splitlines())
                if store.actions_log.exists()
                else 0
            )
            call_tool(
                store,
                "reschedule_session",
                {
                    "caller_id": caller_id,
                    "role": role,
                    "args": {"session_id": "S999", "new_datetime": "2026-12-28T17:30:00+05:30"},
                },
            )
            final_log_lines = (
                len(store.actions_log.read_text(encoding="utf-8").strip().splitlines())
                if store.actions_log.exists()
                else 0
            )
            assert final_log_lines == initial_log_lines, "Failed action was logged"

    @settings(max_examples=50, deadline=None)
    @given(
        key=st.text(
            alphabet=st.characters(whitelist_categories=("L", "N")), min_size=1, max_size=24
        ),
        second_tool=st.sampled_from(["escalate_to_coach", "log_feedback"]),
    )
    def test_idempotency_key_isolated_across_callers_and_tools(self, key, second_tool):
        """Any arbitrary idempotency_key is strictly scoped by (caller_id, role, tool_name)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            store = _fresh_store(tmpdir)
            r_p014 = call_tool(
                store,
                "reschedule_session",
                {
                    "caller_id": "P014",
                    "role": "parent",
                    "args": {
                        "session_id": "S005",
                        "new_datetime": "2026-12-28T17:30:00+05:30",
                        "idempotency_key": key,
                    },
                },
            )
            assert r_p014["ok"]

            probe = call_tool(
                store,
                "reschedule_session",
                {
                    "caller_id": "P001",
                    "role": "parent",
                    "args": {
                        "session_id": "S005",
                        "new_datetime": "2026-12-28T17:30:00+05:30",
                        "idempotency_key": key,
                    },
                },
            )
            assert not probe["ok"] and probe["error"]["code"] == "forbidden"

            second_args = (
                {
                    "student_id": "ST001",
                    "reason": "other",
                    "summary": "Follow up",
                    "idempotency_key": key,
                }
                if second_tool == "escalate_to_coach"
                else {"student_id": "ST001", "text": "Doing great", "idempotency_key": key}
            )
            r_p001 = call_tool(
                store,
                second_tool,
                {"caller_id": "P001", "role": "parent", "args": second_args},
            )
            assert r_p001["ok"]
            entity = (
                r_p001["data"]["task"]
                if second_tool == "escalate_to_coach"
                else r_p001["data"]["feedback"]
            )
            assert entity["student_id"] == "ST001"
            assert "session" not in r_p001["data"]

    @settings(max_examples=50, deadline=None)
    @given(
        key=st.text(
            alphabet=st.characters(whitelist_categories=("L", "N")), min_size=1, max_size=24
        )
    )
    def test_idempotency_key_argument_mismatch_rejected(self, key):
        """Reusing an idempotency_key with modified arguments fails without duplicating logs."""
        with tempfile.TemporaryDirectory() as tmpdir:
            store = _fresh_store(tmpdir)
            first = call_tool(
                store,
                "escalate_to_coach",
                {
                    "caller_id": "P001",
                    "role": "parent",
                    "args": {
                        "student_id": "ST001",
                        "reason": "other",
                        "summary": "Initial",
                        "idempotency_key": key,
                    },
                },
            )
            assert first["ok"]
            second = call_tool(
                store,
                "escalate_to_coach",
                {
                    "caller_id": "P001",
                    "role": "parent",
                    "args": {
                        "student_id": "ST001",
                        "reason": "other",
                        "summary": "Modified",
                        "idempotency_key": key,
                    },
                },
            )
            assert not second["ok"] and second["error"]["code"] == "invalid_request"
            lines = store.actions_log.read_text(encoding="utf-8").strip().splitlines()
            assert len(lines) == 1

    def test_log_format_valid_jsonl(self):
        """Action log is valid JSONL with required fields."""
        with tempfile.TemporaryDirectory() as tmpdir:
            store = _fresh_store(tmpdir)
            call_tool(
                store,
                "reschedule_session",
                {
                    "caller_id": "P014",
                    "role": "parent",
                    "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
                },
            )
            log_content = store.actions_log.read_text(encoding="utf-8").strip()
            assert log_content, "Log should not be empty"
            for line in log_content.splitlines():
                entry = json.loads(line)
                required = {"at", "action", "caller_id", "role", "args", "result"}
                assert all(k in entry for k in required), f"Missing required field in log: {entry}"


# ---------------------------------------------------------------------------
# Property 5: State Mutation Invariants
# ---------------------------------------------------------------------------


class TestStateMutationProperties:
    """State changes must be correct and consistently visible across authorized callers."""

    @settings(max_examples=50, deadline=None)
    @given(
        caller=caller_strategy(),
        day=st.integers(min_value=5, max_value=25),
        hour=st.integers(min_value=8, max_value=20),
    )
    def test_reschedule_is_visible_to_all_authorized(self, caller, day, hour):
        """Successful reschedule visible to teen, all linked parents, and coach."""
        caller_id, role = caller
        with tempfile.TemporaryDirectory() as tmpdir:
            store = _fresh_store(tmpdir)
            session = _eligible_active_session(store, caller_id, role)
            if session is None:
                return

            target_start = datetime(2027, 1, day, hour, 0, tzinfo=IST)
            if target_start == session["start"]:
                return
            target_end = target_start + timedelta(minutes=session["duration_min"])
            if overlaps_winter_break(target_start, target_end):
                return

            # Avoid synthetic collision with another active scheduled session for same student/mentor.
            for other in store.sessions.values():
                if other["session_id"] == session["session_id"] or other["status"] != "scheduled":
                    continue
                if (
                    other["student_id"] != session["student_id"]
                    and other["mentor_id"] != session["mentor_id"]
                ):
                    continue
                other_end = other["start"] + timedelta(minutes=other["duration_min"])
                if target_start < other_end and other["start"] < target_end:
                    return

            new_time = iso(target_start)
            moved = call_tool(
                store,
                "reschedule_session",
                {
                    "caller_id": caller_id,
                    "role": role,
                    "args": {"session_id": session["session_id"], "new_datetime": new_time},
                },
            )
            assert moved["ok"], moved

            student_id = session["student_id"]
            all_callers = [(student_id, "teen")]
            for pid, parent in store.parents.items():
                if student_id in parent["student_ids"]:
                    all_callers.append((pid, "parent"))
            all_callers.append((store.students[student_id]["coach_id"], "coach"))

            for c_id, c_role in all_callers:
                resp = call_tool(
                    store,
                    "list_sessions",
                    {
                        "caller_id": c_id,
                        "role": c_role,
                        "args": {"student_id": student_id, "status": "upcoming"},
                    },
                )
                assert resp["ok"]
                times = [
                    s["start"]
                    for s in resp["data"]["sessions"]
                    if s["session_id"] == session["session_id"]
                ]
                assert times == [new_time], f"Reschedule not visible to {c_role} {c_id}"
