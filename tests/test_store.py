"""Phase 0: the messy raw data is cleaned once, at load."""

from datetime import date

from app.timeutil import iso


def test_duplicate_session_row_is_collapsed(store):
    import json

    raw = json.load(open(store.data_dir / "sessions.json", encoding="utf-8"))
    assert sum(s["session_id"] == "S057" for s in raw) == 2
    assert len(store.sessions) == len(raw) - 1


def test_utc_timestamps_are_rendered_in_ist(store):
    assert iso(store.sessions["S007"]["start"]) == "2026-12-21T11:30:00+05:30"
    assert iso(store.sessions["S008"]["start"]) == "2026-12-20T18:00:00+05:30"


def test_stale_scheduled_session_in_the_past_is_not_scheduled(store):
    # S006 is "scheduled" for 15 Dec; its note says it happened.
    assert store.sessions["S006"]["status"] == "completed"


def test_future_sessions_keep_their_status(store):
    assert store.sessions["S001"]["status"] == "scheduled"
    assert store.sessions["S007"]["status"] == "scheduled"  # 11:30 today, "now" is 10:00
    assert store.sessions["S009"]["status"] == "cancelled"


def test_progress_student_ids_are_normalised(store):
    assert {e["student_id"] for e in store.progress} <= set(store.students)
    assert "L010" in [e["log_id"] for e in store.progress if e["student_id"] == "ST003"]


def test_day_first_progress_dates_are_parsed(store):
    by_id = {e["log_id"]: e["date"] for e in store.progress}
    assert by_id["L006"] == date(2026, 12, 17)
    assert by_id["L023"] == date(2026, 12, 7)
    assert by_id["L042"] == date(2026, 11, 9)


def test_progress_is_sorted_by_date(store):
    dates = [e["date"] for e in store.progress]
    assert dates == sorted(dates)


def test_student_name_is_cleaned(store):
    assert store.students["ST011"]["name"] == "Aarav Khanna"
    assert store.students["ST014"]["name"] == "Kiara D'Souza"  # untouched


def test_superseded_faqs_are_dropped(store):
    ids = {f["faq_id"] for f in store.faqs}
    assert {"F017", "F018"} <= ids
    assert not ({"F002", "F003"} & ids)


def test_now_comes_from_meta_not_the_system_clock(store):
    assert iso(store.now) == "2026-12-21T10:00:00+05:30"


def test_reset_restores_data_and_clears_log(store):
    store.sessions["S001"]["status"] = "cancelled"
    store.log_action("x", "P001", "parent", {}, {})
    assert store.actions_log.read_text() != ""
    store.reset()
    assert store.sessions["S001"]["status"] == "scheduled"
    assert store.actions_log.read_text() == ""
