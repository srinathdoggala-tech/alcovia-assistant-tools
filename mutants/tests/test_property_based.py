"""Property-based tests using Hypothesis - tests invariants that must ALWAYS hold."""
import pytest
from hypothesis import given, strategies as st, settings, assume, example
from hypothesis.strategies import composite

from app.store import Store
from app.tools import call_tool
from tests.conftest import Store as TestStore


# ---------------------------------------------------------------------------
# Strategy definitions
# ---------------------------------------------------------------------------

@composite
def caller_strategy(draw):
    """Generate valid (caller_id, role) pairs that exist in the data."""
    store = TestStore()
    valid = (
        [(sid, "teen") for sid in store.students] +
        [(pid, "parent") for pid in store.parents] +
        [(cid, "coach") for cid in store.coaches]
    )
    return draw(st.sampled_from(valid))


@composite
def valid_student_for_caller(draw, caller_id, role):
    """Generate a student_id that the caller is authorized to access."""
    store = TestStore()
    if role == "teen":
        return draw(st.just(caller_id))
    elif role == "parent":
        students = [s["student_id"] for s in store.students.values() if caller_id in s["parent_ids"]]
        return draw(st.sampled_from(students))
    else:  # coach
        students = [s["student_id"] for s in store.students.values() if s["coach_id"] == caller_id]
        return draw(st.sampled_from(students))


@composite
def invalid_student_id(draw):
    """Generate student IDs that don't exist."""
    return draw(st.text(alphabet=st.characters(whitelist_categories=('Lu', 'Nd')), min_size=4, max_size=10)
                .filter(lambda x: not x.startswith("ST")))


@composite
def valid_session_for_caller(draw, caller_id, role):
    """Generate a session_id the caller can access."""
    store = TestStore()
    if role == "teen":
        sessions = [s for s in store.sessions.values() if s["student_id"] == caller_id]
    elif role == "parent":
        student_ids = [s["student_id"] for s in store.students.values() if caller_id in s["parent_ids"]]
        sessions = [s for s in store.sessions.values() if s["student_id"] in student_ids]
    else:
        student_ids = [s["student_id"] for s in store.students.values() if s["coach_id"] == caller_id]
        sessions = [s for s in store.sessions.values() if s["student_id"] in student_ids]
    if not sessions:
        return draw(st.none())
    return draw(st.sampled_from([s["session_id"] for s in sessions]))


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
        store = TestStore()
        r1 = call_tool(store, "list_students", {"caller_id": caller_id, "role": role, "args": {}})
        r2 = call_tool(store, "list_students", {"caller_id": caller_id, "role": role, "args": {}})
        assert r1 == r2, "Caller scope must be deterministic"

    @settings(max_examples=200, deadline=None)
    @given(caller=caller_strategy(), student=invalid_student_id())
    def test_unknown_student_always_forbidden_or_not_found(self, caller, student):
        """Unknown student IDs never succeed."""
        caller_id, role = caller
        store = TestStore()
        for tool in ["get_roadmap", "list_sessions", "get_progress"]:
            resp = call_tool(store, tool, {
                "caller_id": caller_id, "role": role, "args": {"student_id": student}
            })
            assert not resp["ok"], f"{tool} should fail for unknown student"
            assert resp["error"]["code"] in ("forbidden", "not_found")

    @settings(max_examples=200, deadline=None)
    @given(caller=caller_strategy())
    def test_cannot_access_other_family_students(self, caller):
        """Caller can never access students outside their scope."""
        caller_id, role = caller
        store = TestStore()
        # Get all students this caller CAN access
        resp = call_tool(store, "list_students", {"caller_id": caller_id, "role": role, "args": {}})
        allowed = {s["student_id"] for s in resp["data"]["students"]}
        all_students = set(store.students.keys())
        forbidden = all_students - allowed

        for sid in forbidden:
            resp = call_tool(store, "get_roadmap", {
                "caller_id": caller_id, "role": role, "args": {"student_id": sid}
            })
            assert not resp["ok"]
            assert resp["error"]["code"] == "forbidden", f"{caller_id} accessed {sid}"


# ---------------------------------------------------------------------------
# Property 2: Scheduling Policy Invariants
# ---------------------------------------------------------------------------

class TestSchedulingProperties:
    """Scheduling rules that must hold for ALL valid reschedule attempts."""

    @settings(max_examples=100, deadline=None)
    @given(caller=caller_strategy())
    def test_reschedule_never_creates_overlap(self, caller):
        """Reschedule never creates overlapping sessions for same student or mentor."""
        caller_id, role = caller
        store = TestStore()

        # Get a valid session for this caller
        sessions = [
            s for s in store.sessions.values()
            if s["status"] == "scheduled" and s["start"] >= store.now
        ]
        if not sessions:
            return

        # Try to reschedule each to a time that would overlap with another
        for session in sessions[:5]:  # Limit for speed
            student_id = session["student_id"]
            mentor_id = session["mentor_id"]

            # Find another session that would overlap
            for other in store.sessions.values():
                if other["session_id"] == session["session_id"]:
                    continue
                if other["status"] != "scheduled":
                    continue
                if other["student_id"] != student_id and other["mentor_id"] != mentor_id:
                    continue

                # Try to move session to overlap with other
                overlap_start = other["start"]
                resp = call_tool(store, "reschedule_session", {
                    "caller_id": caller_id, "role": role,
                    "args": {"session_id": session["session_id"], "new_datetime": overlap_start.isoformat()}
                })

                # Must be forbidden (not our session) or invalid (overlap)
                if session["student_id"] not in {
                    s["student_id"] for s in store.students.values()
                    if caller_id in (s.get("parent_ids", []) if role == "parent" else []) or
                       s["coach_id"] == caller_id or s["student_id"] == caller_id
                }:
                    # Not our session
                    continue

                assert not resp["ok"], "Overlapping reschedule should fail"
                assert resp["error"]["code"] in ("forbidden", "invalid_request")

    @settings(max_examples=100, deadline=None)
    @given(caller=caller_strategy())
    def test_winter_break_never_violated(self, caller):
        """No reschedule can land in winter break."""
        from app.policy import BREAK_START, BREAK_END
        from datetime import timedelta

        caller_id, role = caller
        store = TestStore()

        sessions = [
            s for s in store.sessions.values()
            if s["status"] == "scheduled" and s["start"] >= store.now
        ]
        if not sessions:
            return

        for session in sessions[:3]:
            # Try each day in winter break
            from datetime import datetime, timezone
            for day_offset in range((BREAK_END - BREAK_START).days + 1):
                break_day = BREAK_START + timedelta(days=day_offset)
                test_time = datetime.combine(break_day, datetime.min.time().replace(hour=14, minute=30)).replace(tzinfo=timezone.utc)

                # Only test if caller can access this session
                resp = call_tool(store, "reschedule_session", {
                    "caller_id": caller_id, "role": role,
                    "args": {"session_id": session["session_id"], "new_datetime": test_time.isoformat() + "+05:30"}
                })

                if resp["ok"]:
                    # Check if it actually landed in break (might be forbidden for other reasons)
                    new_start = store.sessions[session["session_id"]]["start"]
                    assert not (BREAK_START <= new_start.date() <= BREAK_END), \
                        "Session landed in winter break!"


# ---------------------------------------------------------------------------
# Property 3: Data Integrity Invariants
# ---------------------------------------------------------------------------

class TestDataIntegrityProperties:
    """Data integrity rules that must hold."""

    def test_no_duplicate_session_ids(self):
        """No duplicate session IDs in store."""
        store = TestStore()
        ids = list(store.sessions.keys())
        assert len(ids) == len(set(ids)), "Duplicate session IDs found"

    def test_all_progress_students_exist(self):
        """Every progress log references a valid student."""
        store = TestStore()
        for entry in store.progress:
            assert entry["student_id"] in store.students, \
                f"Progress entry {entry['log_id']} references unknown student {entry['student_id']}"

    def test_all_sessions_reference_valid_students(self):
        """Every session references a valid student."""
        store = TestStore()
        for session in store.sessions.values():
            assert session["student_id"] in store.students, \
                f"Session {session['session_id']} references unknown student {session['student_id']}"

    def test_coach_student_mapping_consistent(self):
        """Every student's coach exists and has that student."""
        store = TestStore()
        for student in store.students.values():
            assert student["coach_id"] in store.coaches, \
                f"Student {student['student_id']} has unknown coach {student['coach_id']}"
            assert student["student_id"] in store.coaches[student["coach_id"]]["student_ids"], \
                f"Coach {student['coach_id']} doesn't list student {student['student_id']}"

    def test_parent_student_mapping_consistent(self):
        """Every student's parents exist and list that student."""
        store = TestStore()
        for student in store.students.values():
            for pid in student["parent_ids"]:
                assert pid in store.parents, f"Student {student['student_id']} has unknown parent {pid}"
                assert student["student_id"] in store.parents[pid]["student_ids"], \
                    f"Parent {pid} doesn't list student {student['student_id']}"

    def test_faq_audience_filtering_correct(self):
        """Internal FAQs only visible to coaches."""
        store = TestStore()
        internal_faqs = [f for f in store.faqs if f["audience"] == "internal"]
        public_faqs = [f for f in store.faqs if f["audience"] == "all"]

        # Teens/parents should only see public
        for caller_id, role in [("ST001", "teen"), ("P001", "parent")]:
            for faq in internal_faqs:
                resp = call_tool(TestStore(), "search_faqs", {
                    "caller_id": caller_id, "role": role,
                    "args": {"query": faq["question"]}
                })
                if resp["ok"]:
                    returned_ids = {r["faq_id"] for r in resp["data"]["results"]}
                    assert faq["faq_id"] not in returned_ids, \
                        f"{role} {caller_id} saw internal FAQ {faq['faq_id']}"

        # Coaches should see internal
        for faq in internal_faqs:
            resp = call_tool(TestStore(), "search_faqs", {
                "caller_id": "C01", "role": "coach",
                "args": {"query": faq["question"]}
            })
            if resp["ok"]:
                returned_ids = {r["faq_id"] for r in resp["data"]["results"]}
                assert faq["faq_id"] in returned_ids, \
                    f"Coach C01 couldn't see internal FAQ {faq['faq_id']}"


# ---------------------------------------------------------------------------
# Property 4: Action Log Invariants
# ---------------------------------------------------------------------------

class TestActionLogProperties:
    """Action log integrity."""

    @settings(max_examples=50, deadline=None)
    @given(caller=caller_strategy())
    def test_failed_actions_never_logged(self, caller):
        """Failed reschedules/escalations/feedback never appear in log."""
        caller_id, role = caller
        store = TestStore()
        initial_log_lines = len(store.actions_log.read_text().strip().splitlines()) if store.actions_log.exists() else 0

        # Try invalid reschedule
        call_tool(store, "reschedule_session", {
            "caller_id": caller_id, "role": role,
            "args": {"session_id": "S999", "new_datetime": "2026-12-28T17:30:00+05:30"}
        })

        final_log_lines = len(store.actions_log.read_text().strip().splitlines()) if store.actions_log.exists() else 0
        assert final_log_lines == initial_log_lines, "Failed action was logged"

    def test_log_format_valid_jsonl(self):
        """Action log is valid JSONL with required fields."""
        store = TestStore()
        # Perform a valid action
        call_tool(store, "reschedule_session", {
            "caller_id": "P014", "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"}
        })

        log_content = store.actions_log.read_text().strip()
        assert log_content, "Log should not be empty"
        for line in log_content.splitlines():
            import json
            entry = json.loads(line)
            required = {"at", "action", "caller_id", "role", "args", "result"}
            assert all(k in entry for k in required), f"Missing required field in log: {entry}"


# ---------------------------------------------------------------------------
# Property 5: State Mutation Invariants
# ---------------------------------------------------------------------------

class TestStateMutationProperties:
    """State changes must be correct."""

    @settings(max_examples=50, deadline=None)
    @given(caller=caller_strategy())
    def test_reschedule_is_visible_to_all_authorized(self, caller):
        """Successful reschedule visible to all authorized viewers."""
        caller_id, role = caller
        store = TestStore()

        # Find a session this caller can reschedule
        sessions = [
            s for s in store.sessions.values()
            if s["status"] == "scheduled" and s["start"] >= store.now
        ]
        if not sessions:
            return

        # Filter to sessions this caller can access
        allowed = []
        for s in sessions:
            resp = call_tool(store, "reschedule_session", {
                "caller_id": caller_id, "role": role,
                "args": {"session_id": s["session_id"], "new_datetime": "2026-12-28T17:30:00+05:30"}
            })
            if resp["ok"]:
                allowed.append(s)

        if not allowed:
            return

        session = allowed[0]
        # Reschedule it
        new_time = "2026-12-28T17:30:00+05:30"
        call_tool(store, "reschedule_session", {
            "caller_id": caller_id, "role": role,
            "args": {"session_id": session["session_id"], "new_datetime": new_time}
        })

        # Verify visible to ALL authorized callers for that student
        student_id = session["student_id"]
        # Find all callers who can access this student
        all_callers = []
        # Teen
        all_callers.append((student_id, "teen"))
        # Parents
        for pid, parent in store.parents.items():
            if student_id in parent["student_ids"]:
                all_callers.append((pid, "parent"))
        # Coach
        coach_id = store.students[student_id]["coach_id"]
        all_callers.append((coach_id, "coach"))

        for c_id, c_role in all_callers:
            resp = call_tool(store, "list_sessions", {
                "caller_id": c_id, "role": c_role,
                "args": {"student_id": student_id, "status": "upcoming"}
            })
            if resp["ok"]:
                times = [s["start"] for s in resp["data"]["sessions"] if s["session_id"] == session["session_id"]]
                if times:
                    assert new_time in times, f"Reschedule not visible to {c_role} {c_id}"


# ---------------------------------------------------------------------------
# Configuration for Hypothesis
# ---------------------------------------------------------------------------

# Run with: pytest tests/test_property_based.py -v --hypothesis-show-statistics