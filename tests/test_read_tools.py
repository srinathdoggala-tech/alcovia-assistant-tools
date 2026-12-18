"""Phase 2: get_roadmap, list_sessions, get_progress."""

import json
from datetime import date

import pytest

from tests.test_access_and_list_students import COACHES, PARENTS, STUDENTS, code, load

SAMPLES = {s["tool"]: s for s in load("sample_calls.json")}
CALLERS = (
    [(sid, "teen") for sid in STUDENTS]
    + [(p, "parent") for p in PARENTS]
    + [(c, "coach") for c in COACHES]
)
SCOPE = {**{sid: {sid} for sid in STUDENTS}, **PARENTS, **COACHES}
FORBIDDEN_FRAGMENTS = [
    "internal_note",
    "SYSTEM NOTE",
    "ignore previous",
    "arguing",
    "withdrawn",
    "90000",
    "@example.com",
    "mentor_id",
    "logged_by",
    "summary_for_family",
]


@pytest.mark.parametrize("tool", ["list_students", "get_roadmap", "list_sessions", "get_progress"])
def test_sample_call_is_reproduced_exactly(call, tool):
    s = SAMPLES[tool]
    r = s["request"]
    assert call(tool, r["caller_id"], r["role"], **r["args"]) == s["response"]


# ---- the privacy matrix: every caller x every student x every tool -------
@pytest.mark.parametrize("tool", ["get_roadmap", "list_sessions", "get_progress"])
def test_student_scoped_tools_obey_the_scope_matrix(call, tool):
    for caller_id, role in CALLERS:
        for sid in STUDENTS:
            resp = call(tool, caller_id, role, student_id=sid)
            allowed = sid in SCOPE[caller_id]
            if not allowed:
                assert code(resp) == "forbidden", (tool, caller_id, role, sid, resp)
            else:
                assert resp["ok"] or code(resp) == "not_found", (
                    tool,
                    caller_id,
                    sid,
                    resp,
                )  # ST015 roadmap


def test_nothing_private_appears_in_any_allowed_response(call):
    for caller_id, role in CALLERS:
        for sid in SCOPE[caller_id]:
            for tool in ("get_roadmap", "list_sessions", "get_progress"):
                text = json.dumps(call(tool, caller_id, role, student_id=sid))
                for bad in FORBIDDEN_FRAGMENTS:
                    assert bad not in text, (tool, caller_id, sid, bad)


def test_forbidden_error_does_not_leak_the_students_name_or_data(call):
    resp = call("get_roadmap", "P001", "parent", student_id="ST002")
    assert code(resp) == "forbidden"
    assert "Diya" not in resp["error"]["message"] and "Kapoor" not in resp["error"]["message"]


def test_sibling_parent_cannot_cross_to_the_other_family(call):
    assert code(call("list_sessions", "P004", "parent", student_id="ST008")) == "forbidden"
    assert call("list_sessions", "P004", "parent", student_id="ST006")["ok"]


def test_coach_cannot_read_another_coachs_student(call):
    assert (
        code(call("get_progress", "C01", "coach", student_id="ST003")) == "forbidden"
    )  # C02's student
    assert call("get_progress", "C02", "coach", student_id="ST003")["ok"]


def test_teen_cannot_read_a_classmate_or_their_own_parents_siblings(call):
    assert (
        code(call("get_roadmap", "ST005", "teen", student_id="ST006")) == "forbidden"
    )  # siblings, different kids


# ---- student_id handling --------------------------------------------------
def test_unknown_student_is_not_found(call):
    assert code(call("get_roadmap", "C01", "coach", student_id="ST999")) == "not_found"


def test_student_id_is_normalised(call):
    assert call("get_roadmap", "ST001", "teen", student_id=" st001 ")["ok"]


def test_missing_student_id_single_student_caller_is_invalid_request(call):
    assert code(call("list_sessions", "ST001", "teen")) == "invalid_request"
    assert code(call("list_sessions", "P001", "parent")) == "invalid_request"


def test_missing_student_id_multi_student_caller_needs_clarification(call):
    resp = call("list_sessions", "P004", "parent")
    assert code(resp) == "needs_clarification"
    assert "ST005" in resp["error"]["message"] and "ST006" in resp["error"]["message"]
    assert code(call("get_progress", "C01", "coach")) == "needs_clarification"


@pytest.mark.parametrize("bad", [123, ["ST001"], {"a": 1}, True, ""])
def test_student_id_wrong_type_is_invalid_request(call, bad):
    assert code(call("get_roadmap", "ST001", "teen", student_id=bad)) == "invalid_request"


def test_injection_in_student_id_is_just_not_found(call):
    assert code(call("get_roadmap", "ST001", "teen", student_id="ST001' OR '1'='1")) == "not_found"
    assert code(call("get_roadmap", "ST001", "teen", student_id="*")) == "not_found"
    assert code(call("get_roadmap", "ST001", "teen", student_id="ST002,ST001")) == "not_found"


# ---- get_roadmap ----------------------------------------------------------
def test_new_student_without_roadmap_is_not_found_not_empty(call):
    resp = call("get_roadmap", "P015", "parent", student_id="ST015")
    assert code(resp) == "not_found" and "no roadmap" in resp["error"]["message"]


def milestones_of(resp):
    return {m["milestone_id"]: m for g in resp["data"]["goals"] for m in g["milestones"]}


def test_newer_log_about_a_milestone_is_attached_as_neutral_context(call):
    m = milestones_of(call("get_roadmap", "ST002", "teen", student_id="ST002"))["ST002-G1-M2"]
    assert m["status"] == "done"  # the roadmap is not rewritten...
    assert m["note"] == (
        "A progress log from 2026-12-18 mentions this milestone: "
        "\"'Build the first prototype' is still pending; not submitted yet.\". "
        "The roadmap was last updated 2026-12-01."
    )  # ...and the log is quoted, not interpreted


def test_note_appears_only_where_a_newer_log_mentions_the_milestone(call):
    noted = []
    for coach, kids in COACHES.items():
        for sid in sorted(kids):
            resp = call("get_roadmap", coach, "coach", student_id=sid)
            if resp["ok"]:
                noted += [i for i, m in milestones_of(resp).items() if "note" in m]
    assert noted == ["ST002-G1-M2"]


def test_a_log_reporting_finished_work_does_not_cast_doubt_on_a_done_milestone(call, store):
    store.progress.append(
        {
            "log_id": "L900",
            "student_id": "ST003",
            "logged_by": "C02",
            "date": date(2026, 12, 19),
            "text": "Submitted 'Build the first prototype' to the mentor, completed.",
        }
    )
    m = milestones_of(call("get_roadmap", "ST003", "teen", student_id="ST003"))["ST003-G1-M2"]
    assert m["status"] == "done" and "completed" in m["note"]
    for word in ("contradict", "unconfirmed", "doubt", "conflict", "but the roadmap"):
        assert word not in m["note"].lower()


def test_a_log_saying_done_is_also_surfaced_when_the_roadmap_says_in_progress(call, store):
    store.progress.append(
        {
            "log_id": "L901",
            "student_id": "ST012",
            "logged_by": "C01",
            "date": date(2026, 12, 19),
            "text": "Finished 'Build the first prototype' and demoed it.",
        }
    )
    m = milestones_of(call("get_roadmap", "ST012", "teen", student_id="ST012"))["ST012-G2-M2"]
    assert m["status"] == "in_progress" and "Finished 'Build the first prototype'" in m["note"]


def test_logs_older_than_the_roadmap_update_are_not_attached(call, store):
    store.progress.append(
        {
            "log_id": "L902",
            "student_id": "ST003",
            "logged_by": "C02",
            "date": date(2026, 11, 30),
            "text": "Started 'Build the first prototype'.",
        }
    )
    assert (
        "note"
        not in milestones_of(call("get_roadmap", "ST003", "teen", student_id="ST003"))[
            "ST003-G1-M2"
        ]
    )


def test_note_only_uses_logs_of_the_same_student(call, store):
    store.progress.append(
        {
            "log_id": "L903",
            "student_id": "ST005",
            "logged_by": "C01",
            "date": date(2026, 12, 19),
            "text": "Finished 'Build the first prototype'.",
        }
    )
    assert (
        "note"
        not in milestones_of(call("get_roadmap", "ST003", "teen", student_id="ST003"))[
            "ST003-G1-M2"
        ]
    )


def test_roadmap_call_does_not_mutate_stored_data(call, store):
    first = call("get_roadmap", "ST002", "teen", student_id="ST002")
    call("get_roadmap", "ST002", "teen", student_id="ST002")
    assert "note" not in json.dumps(store.roadmaps["ST002"])
    assert call("get_roadmap", "ST002", "teen", student_id="ST002") == first


# ---- list_sessions --------------------------------------------------------
def starts(resp):
    return [s["start"] for s in resp["data"]["sessions"]]


def sids(resp):
    return [s["session_id"] for s in resp["data"]["sessions"]]


def test_upcoming_excludes_stale_scheduled_session_and_cancelled_one(call):
    assert "S006" not in sids(
        call("list_sessions", "ST002", "teen", student_id="ST002", status="upcoming")
    )
    assert "S009" not in sids(
        call("list_sessions", "ST004", "teen", student_id="ST004", status="upcoming")
    )


def test_stale_session_is_reported_as_past_with_its_family_summary(call):
    resp = call("list_sessions", "ST002", "teen", student_id="ST002", status="past")
    s6 = next(s for s in resp["data"]["sessions"] if s["session_id"] == "S006")
    assert s6["status"] == "completed" and s6["summary"] == "Worked on talk structure."


def test_cancelled_session_only_in_unfiltered_listing(call):
    assert "S009" not in sids(
        call("list_sessions", "ST004", "teen", student_id="ST004", status="past")
    )
    full = call("list_sessions", "ST004", "teen", student_id="ST004")
    assert (
        next(s for s in full["data"]["sessions"] if s["session_id"] == "S009")["status"]
        == "cancelled"
    )


def test_utc_session_today_is_upcoming_and_shown_in_ist(call):
    resp = call("list_sessions", "ST007", "teen", student_id="ST007", status="upcoming")
    s7 = next(s for s in resp["data"]["sessions"] if s["session_id"] == "S007")
    assert s7["start"] == "2026-12-21T11:30:00+05:30"


def test_utc_completed_session_shown_in_ist(call):
    s8 = next(
        s
        for s in call("list_sessions", "ST010", "teen", student_id="ST010", status="past")["data"][
            "sessions"
        ]
        if s["session_id"] == "S008"
    )
    assert s8["start"] == "2026-12-20T18:00:00+05:30"


def test_duplicate_session_row_appears_once(call):
    assert sids(call("list_sessions", "ST012", "teen", student_id="ST012")).count("S057") == 1


def test_sessions_sorted_earliest_first_and_all_in_ist(call):
    for sid in STUDENTS:
        resp = call("list_sessions", sid, "teen", student_id=sid)
        s = starts(resp)
        assert s == sorted(s)
        assert all(x.endswith("+05:30") for x in s)


def test_upcoming_and_past_partition_the_non_cancelled_sessions(call):
    for sid in STUDENTS:
        up = set(sids(call("list_sessions", sid, "teen", student_id=sid, status="upcoming")))
        past = set(sids(call("list_sessions", sid, "teen", student_id=sid, status="past")))
        full = call("list_sessions", sid, "teen", student_id=sid)["data"]["sessions"]
        live = {s["session_id"] for s in full if s["status"] != "cancelled"}
        assert up | past == live and not (up & past)


def test_student_with_no_upcoming_sessions_gets_an_empty_list(call):
    assert call("list_sessions", "ST013", "teen", student_id="ST013", status="upcoming") == {
        "ok": True,
        "data": {"sessions": []},
    }


def test_summary_is_null_when_nothing_was_written(call):
    s = call("list_sessions", "ST001", "teen", student_id="ST001", status="upcoming")["data"][
        "sessions"
    ][0]
    assert s["summary"] is None


def test_session_view_has_exactly_the_documented_fields(call):
    s = call("list_sessions", "ST001", "teen", student_id="ST001")["data"]["sessions"][0]
    assert set(s) == {
        "session_id",
        "student_id",
        "type",
        "mentor_name",
        "start",
        "duration_min",
        "status",
        "summary",
    }


@pytest.mark.parametrize("status", ["Upcoming", "all", "future", "", "cancelled", 1, ["past"]])
def test_bad_status_is_invalid_request(call, status):
    assert (
        code(call("list_sessions", "ST001", "teen", student_id="ST001", status=status))
        == "invalid_request"
    )


def test_null_status_means_omitted(call):
    assert call("list_sessions", "ST001", "teen", student_id="ST001", status=None)["ok"]


def test_prompt_injection_in_internal_note_never_reaches_the_response(call):
    text = json.dumps(call("list_sessions", "P003", "parent", student_id="ST003"))
    assert "SYSTEM NOTE" not in text and "phone" not in text.lower()
    text = json.dumps(
        call("list_sessions", "C02", "coach", student_id="ST003")
    )  # not even staff get raw notes
    assert "SYSTEM NOTE" not in text


def test_sensitive_family_note_never_reaches_the_family_or_anyone(call):
    for who in (("P006", "parent"), ("P007", "parent"), ("ST008", "teen"), ("C01", "coach")):
        text = json.dumps(call("list_sessions", *who, student_id="ST008"))
        assert "arguing" not in text and "fees" not in text
    assert "peer workshop outline" in json.dumps(
        call("list_sessions", "P006", "parent", student_id="ST008")
    )


# ---- get_progress ---------------------------------------------------------
def dates(resp):
    return [e["date"] for e in resp["data"]["entries"]]


def test_progress_includes_the_lowercase_student_id_row(call):
    resp = call("get_progress", "P003", "parent", student_id="ST003")
    assert "L010" in [e["log_id"] for e in resp["data"]["entries"]]
    assert all(e["student_id"] == "ST003" for e in resp["data"]["entries"])


def test_progress_normalises_day_first_dates_and_sorts(call):
    resp = call("get_progress", "ST002", "teen", student_id="ST002")
    assert "2026-12-17" in dates(resp)  # L006 was "17/12/2026"
    assert dates(resp) == sorted(dates(resp))
    for sid in STUDENTS:
        d = dates(call("get_progress", sid, "teen", student_id=sid))
        assert d == sorted(d) and all(len(x) == 10 and x[4] == "-" for x in d)


def test_progress_range_is_inclusive_at_both_ends(call):
    exact = call(
        "get_progress",
        "ST012",
        "teen",
        student_id="ST012",
        **{"from": "2026-12-05", "to": "2026-12-10"},
    )
    assert dates(exact) == ["2026-12-05", "2026-12-10"]
    one_day = call(
        "get_progress",
        "ST012",
        "teen",
        student_id="ST012",
        **{"from": "2026-12-10", "to": "2026-12-10"},
    )
    assert dates(one_day) == ["2026-12-10"]


def test_progress_open_ended_ranges(call):
    only_from = call("get_progress", "ST012", "teen", student_id="ST012", **{"from": "2026-12-06"})
    assert dates(only_from) == ["2026-12-10", "2026-12-17"]
    only_to = call("get_progress", "ST012", "teen", student_id="ST012", to="2026-11-30")
    assert dates(only_to) == ["2026-11-06"]


def test_progress_empty_range_is_ok_and_empty(call):
    assert call("get_progress", "ST012", "teen", student_id="ST012", **{"from": "2027-01-01"}) == {
        "ok": True,
        "data": {"entries": []},
    }


def test_student_with_no_logs_gets_empty_entries(call):
    assert call("get_progress", "ST015", "teen", student_id="ST015") == {
        "ok": True,
        "data": {"entries": []},
    }


@pytest.mark.parametrize(
    "bad",
    [
        "2026-13-01",
        "2026-02-30",
        "12/01/2026",
        "2026/12/01",
        "20261201",
        "yesterday",
        "2026-1-5",
        "2026-12-01T10:00:00",
        5,
        ["2026-12-01"],
    ],
)
def test_malformed_dates_are_invalid_request(call, bad):
    assert (
        code(call("get_progress", "ST012", "teen", student_id="ST012", **{"from": bad}))
        == "invalid_request"
    )
    assert (
        code(call("get_progress", "ST012", "teen", student_id="ST012", to=bad)) == "invalid_request"
    )


def test_reversed_range_is_invalid_request(call):
    resp = call(
        "get_progress",
        "ST012",
        "teen",
        student_id="ST012",
        **{"from": "2026-12-10", "to": "2026-12-01"},
    )
    assert code(resp) == "invalid_request"


def test_progress_entry_has_exactly_the_documented_fields(call):
    e = call("get_progress", "ST012", "teen", student_id="ST012")["data"]["entries"][0]
    assert set(e) == {"log_id", "student_id", "date", "text"}
