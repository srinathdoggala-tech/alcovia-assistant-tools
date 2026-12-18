"""Phase 5: GET /tools is the only thing a model reads, so check it is complete and truthful."""

import pytest

from tests.test_access_and_list_students import load

EXPECTED = {
    "list_students",
    "get_roadmap",
    "list_sessions",
    "get_progress",
    "search_faqs",
    "reschedule_session",
    "escalate_to_coach",
    "log_feedback",
}
SAMPLE_ARGS = {s["tool"]: s["request"]["args"] for s in load("sample_calls.json")}


@pytest.fixture
def tools(client):
    return {t["name"]: t for t in client.get("/tools").json()}


def test_exactly_the_eight_tools_are_listed(tools):
    assert set(tools) == EXPECTED


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_each_tool_is_fully_described(tools, name):
    t = tools[name]
    schema = t["input_schema"]
    assert len(t["description"]) > 150, (
        "a model needs to know when to call this and what errors mean"
    )
    assert schema["type"] == "object" and schema["additionalProperties"] is False
    assert set(schema["required"]) <= set(schema["properties"])
    assert t["parameters"] == schema
    for prop, spec in schema["properties"].items():
        assert spec["type"] == "string" and spec.get("description"), (
            f"{name}.{prop} needs a description"
        )


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_description_says_what_the_errors_mean(tools, name):
    d = tools[name]["description"]
    if name == "list_students":
        return  # cannot fail beyond identity errors
    assert "Errors" in d or "error" in d.lower()


def test_actions_are_labelled_as_real_and_reads_are_not_confused_with_them(tools):
    assert "real family" in tools["reschedule_session"]["description"]
    assert "confirm" in tools["reschedule_session"]["description"].lower()
    assert "nothing is sent" in tools["escalate_to_coach"]["description"]


def test_reschedule_description_matches_the_enforced_rules(tools):
    from app import policy

    d = tools["reschedule_session"]["description"]
    assert f"{int(policy.MIN_NOTICE.total_seconds() // 3600)} hours" in d
    # Updated to match new description with CALENDAR MONTH phrasing
    assert (
        f"{policy.MAX_RESCHEDULES_PER_MONTH} rescheduled sessions per student per CALENDAR MONTH"
        in d
    )
    assert "Dec 30" in d  # description uses "Dec 30 – Jan 3"
    # 07:00-21:00 window was removed as it's not required by the assignment
    assert "07:00" not in d and "21:00" not in d


def test_no_tool_asks_the_model_for_identity(tools):
    for t in tools.values():
        assert not ({"caller_id", "role"} & set(t["input_schema"]["properties"]))


def test_every_documented_sample_argument_is_in_its_schema(tools):
    for name, args in SAMPLE_ARGS.items():
        assert set(args) <= set(tools[name]["input_schema"]["properties"]), name


def test_the_served_schema_is_the_enforced_schema(call):
    # enum in the schema is enforced, and its error names the allowed values
    r = call("list_sessions", "ST001", "teen", student_id="ST001", status="soon")
    assert "upcoming" in r["error"]["message"] and "past" in r["error"]["message"]


def test_required_arguments_missing_never_crash_any_tool(call):
    for name in EXPECTED:
        r = call(
            name, "P004", "parent"
        )  # P004 has two children -> also exercises needs_clarification
        assert r["ok"] or r["error"]["code"] in {"invalid_request", "needs_clarification"}, (
            name,
            r,
        )
