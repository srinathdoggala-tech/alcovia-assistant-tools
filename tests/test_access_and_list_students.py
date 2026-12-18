"""Phase 1: identity, the permission gate, the envelope, and list_students."""

import json

import pytest

DATA = "data"


def load(name):
    return json.load(open(f"{DATA}/{name}", encoding="utf-8"))


PARENTS = {p["parent_id"]: set(p["student_ids"]) for p in load("parents.json")}
COACHES = {c["coach_id"]: set(c["student_ids"]) for c in load("coaches.json")}
STUDENTS = [s["student_id"] for s in load("students.json")]


def ids(resp):
    assert resp["ok"], resp
    return {s["student_id"] for s in resp["data"]["students"]}


def code(resp):
    assert not resp["ok"], resp
    return resp["error"]["code"]


# ---- who sees whom -------------------------------------------------------
@pytest.mark.parametrize("sid", STUDENTS)
def test_teen_sees_only_themselves(call, sid):
    assert ids(call("list_students", sid, "teen")) == {sid}


@pytest.mark.parametrize("pid", sorted(PARENTS))
def test_parent_sees_only_their_children(call, pid):
    assert ids(call("list_students", pid, "parent")) == PARENTS[pid]


@pytest.mark.parametrize("cid", sorted(COACHES))
def test_coach_sees_only_assigned_students(call, cid):
    assert ids(call("list_students", cid, "coach")) == COACHES[cid]


def test_parent_data_in_students_and_parents_files_agree(store):
    # Both files describe the same links; if they ever disagreed we'd have to choose.
    for pid, kids in PARENTS.items():
        assert {s for s, rec in store.students.items() if pid in rec["parent_ids"]} == kids


def test_shared_parentage_both_parents_see_the_child(call):
    assert ids(call("list_students", "P006", "parent")) == {"ST008"}
    assert ids(call("list_students", "P007", "parent")) == {"ST008"}


def test_sample_call_matches_exactly(call):
    resp = call("list_students", "P001", "parent")
    assert resp == {
        "ok": True,
        "data": {
            "students": [
                {
                    "student_id": "ST001",
                    "name": "Ishaan Verma",
                    "grade": 8,
                    "coach_id": "C01",
                    "status": "active",
                }
            ]
        },
    }


def test_no_private_fields_leak_in_student_view(call):
    s = call("list_students", "C01", "coach")["data"]["students"][0]
    assert set(s) == {
        "student_id",
        "name",
        "grade",
        "coach_id",
        "status",
    }  # no phone, no parent_ids
    assert "90000" not in json.dumps(call("list_students", "C01", "coach"))


# ---- identity is checked, not trusted ------------------------------------
@pytest.mark.parametrize(
    "caller,role",
    [
        ("P001", "teen"),
        ("ST001", "parent"),
        ("C01", "parent"),
        ("P001", "coach"),
        ("ST001", "coach"),
        ("C01", "teen"),
        ("P999", "parent"),
        ("ST999", "teen"),
        ("C99", "coach"),
    ],
)
def test_caller_must_exist_in_the_table_for_their_role(call, caller, role):
    assert code(call("list_students", caller, role)) == "forbidden"


@pytest.mark.parametrize("role", ["admin", "", "Parent", None, 5, ["parent"]])
def test_bad_role_is_invalid_request(call, role):
    assert code(call("list_students", "P001", role)) == "invalid_request"


@pytest.mark.parametrize("caller", [None, "", "   ", 7, ["P001"], {"id": "P001"}])
def test_bad_caller_id_is_invalid_request(call, caller):
    assert code(call("list_students", caller, "parent")) == "invalid_request"


def test_caller_id_is_matched_exactly_not_fuzzily(call):
    assert code(call("list_students", "p001", "parent")) == "forbidden"
    assert code(call("list_students", "P00", "parent")) == "forbidden"


def test_identity_cannot_be_smuggled_through_args(call):
    resp = call("list_students", "P001", "parent", caller_id="P002", role="coach")
    assert code(resp) == "invalid_request"
    resp = call("list_students", "P001", "parent", student_id="ST002")
    assert code(resp) == "invalid_request"


# ---- name filter ---------------------------------------------------------
def test_name_filter_is_case_insensitive_and_partial(call):
    assert ids(call("list_students", "C02", "coach", name="AARAV")) == {"ST003", "ST011"}
    assert ids(call("list_students", "C02", "coach", name="  khanna ")) == {"ST011"}
    assert ids(call("list_students", "C02", "coach", name="khanna aarav")) == {"ST011"}


def test_name_filter_cannot_reach_outside_the_callers_scope(call):
    # Aarav Khanna exists, but is not Ishaan's parent's child.
    assert ids(call("list_students", "P001", "parent", name="aarav")) == set()
    assert ids(call("list_students", "C01", "coach", name="aarav")) == set()


def test_name_filter_no_match_is_an_empty_list_not_a_guess(call):
    resp = call("list_students", "C01", "coach", name="zzz")
    assert resp == {"ok": True, "data": {"students": []}}


def test_dirty_name_is_cleaned_in_output(call):
    resp = call("list_students", "P011", "parent")
    assert resp["data"]["students"][0]["name"] == "Aarav Khanna"


def test_wildcard_or_regex_name_matches_nothing(call):
    assert ids(call("list_students", "C01", "coach", name=".*")) == set()
    assert ids(call("list_students", "C01", "coach", name="%")) == set()


def test_name_must_be_a_string(call):
    assert code(call("list_students", "C01", "coach", name=["a"])) == "invalid_request"
    assert code(call("list_students", "C01", "coach", name=12)) == "invalid_request"


def test_paused_student_is_still_listed_with_status(call):
    s = call("list_students", "P013", "parent")["data"]["students"][0]
    assert s["status"] == "paused"


# ---- HTTP layer ----------------------------------------------------------
def test_http_root_endpoint_serves_html(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/html; charset=utf-8"
    assert "<title>Alcovia Assistant" in r.text
    assert 'id="canvas"' in r.text
    assert 'id="inspector"' in r.text


def test_http_roundtrip_and_envelope(client):
    r = client.post(
        "/tools/list_students", json={"caller_id": "P001", "role": "parent", "args": {}}
    )
    assert r.status_code == 200 and r.json()["ok"] is True


def test_http_missing_args_defaults_to_empty(client):
    r = client.post("/tools/list_students", json={"caller_id": "P001", "role": "parent"})
    assert r.json()["ok"] is True


@pytest.mark.parametrize("raw", [b"", b"not json", b"[]", b'"x"', b"null", b"123"])
def test_http_garbage_bodies_are_invalid_request(client, raw):
    r = client.post(
        "/tools/list_students", content=raw, headers={"content-type": "application/json"}
    )
    assert r.json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize(
    "raw",
    [
        b"[" * 200000,
        b'{"a":' * 100000,
        b'\xff\xfe{"a":1}',
        b"9" * 100000,
        b'{"caller_id":"P001","role":"parent","args":{"name":' + b"[" * 900 + b"]" * 900 + b"}}",
    ],
    ids=["deep-array", "deep-object", "bad-utf8", "huge-number", "deep-inside-args"],
)
def test_http_hostile_bodies_get_an_envelope_never_a_500(client, raw):
    r = client.post(
        "/tools/list_students", content=raw, headers={"content-type": "application/json"}
    )
    assert r.status_code == 200
    assert r.json()["ok"] is False and r.json()["error"]["code"] == "invalid_request"


def test_http_args_must_be_an_object(client):
    r = client.post(
        "/tools/list_students", json={"caller_id": "P001", "role": "parent", "args": [1]}
    )
    assert r.json()["error"]["code"] == "invalid_request"


def test_http_unknown_tool_is_not_found(client):
    # Security: always return 200 with error envelope to prevent tool enumeration via HTTP status
    r = client.post("/tools/drop_tables", json={"caller_id": "P001", "role": "parent", "args": {}})
    assert r.status_code == 200
    assert r.json()["error"]["code"] == "not_found"


def test_http_reset_endpoint(client):
    assert client.post("/reset").json() == {"ok": True, "data": {"reset": True}}


def test_error_envelope_shape(call):
    resp = call("list_students", "P999", "parent")
    assert set(resp) == {"ok", "error"} and set(resp["error"]) == {"code", "message"}
    assert resp["error"]["code"] in {
        "forbidden",
        "not_found",
        "invalid_request",
        "needs_clarification",
    }
