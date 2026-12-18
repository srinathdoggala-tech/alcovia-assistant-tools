"""Tests for observability, security hardening, rate limiting, durability, and DI."""

import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, main
from app.policy import overlaps_winter_break
from app.store import Store
from app.timeutil import IST
from app.tools import call_tool


def _make_isolated_app(
    tmp_path: Path, caller_limit: int | None = None, ip_limit: int | None = None
):
    isolated_store = Store(actions_log=tmp_path / "actions.jsonl")
    return isolated_store, main.create_app(
        store_instance=isolated_store,
        caller_rate_limit=caller_limit,
        ip_rate_limit=ip_limit,
    )


# ---------------------------------------------------------------------------
# Health, Metrics, and Request Tracing
# ---------------------------------------------------------------------------


def test_health_live_and_ready_endpoints(tmp_path: Path):
    _, app = _make_isolated_app(tmp_path)
    with TestClient(app) as client:
        live = client.get("/health/live")
        assert live.status_code == 200
        assert live.json()["status"] == "alive"
        assert "X-Request-ID" in live.headers
        assert "X-Response-Time-Ms" in live.headers

        ready = client.get("/health/ready")
        assert ready.status_code == 200
        body = ready.json()
        assert body["status"] == "ready"
        assert body["checks"] == {
            "students_loaded": True,
            "sessions_loaded": True,
            "faqs_loaded": True,
        }


def test_health_ready_returns_503_when_store_uninitialized(tmp_path: Path):
    isolated_store, app = _make_isolated_app(tmp_path)
    isolated_store.students = {}
    with TestClient(app) as client:
        resp = client.get("/health/ready")
        assert resp.status_code == 503
        assert "not initialized" in resp.json()["detail"].lower()


def test_request_id_propagates_and_generates(tmp_path: Path):
    _, app = _make_isolated_app(tmp_path)
    with TestClient(app) as client:
        custom = client.get("/tools", headers={"X-Request-ID": "trace-abc-123"})
        assert custom.status_code == 200
        assert custom.headers["X-Request-ID"] == "trace-abc-123"

        generated = client.get("/tools")
        assert generated.headers["X-Request-ID"].startswith("req-")


def test_prometheus_metrics_and_cardinality_bounds(tmp_path: Path):
    _, app = _make_isolated_app(tmp_path)
    with TestClient(app) as client:
        r1 = client.post(
            "/tools/reschedule_session",
            json={
                "caller_id": "P014",
                "role": "parent",
                "args": {
                    "session_id": "S005",
                    "new_datetime": "2026-12-28T17:30:00+05:30",
                    "idempotency_key": "prom-idem-1",
                },
            },
        )
        assert r1.json()["ok"]
        # Replay triggers IDEM_HITS
        r2 = client.post(
            "/tools/reschedule_session",
            json={
                "caller_id": "P014",
                "role": "parent",
                "args": {
                    "session_id": "S005",
                    "new_datetime": "2026-12-28T17:30:00+05:30",
                    "idempotency_key": "prom-idem-1",
                },
            },
        )
        assert r2.json()["ok"]

        # Probe bogus tool name and bogus path to verify label cardinality stays bounded
        probe_tool = client.post(
            "/tools/secret_probe_tool_xyz",
            json={"caller_id": "P001", "role": "parent", "args": {}},
        )
        assert probe_tool.status_code == 200 and not probe_tool.json()["ok"]
        probe_path = client.get("/random_nonexistent_route_987")
        assert probe_path.status_code == 404

        metrics_resp = client.get("/metrics")
        assert metrics_resp.status_code == 200
        text = metrics_resp.text
        for expected_metric in (
            "alcovia_requests_total",
            "alcovia_request_latency_seconds",
            "alcovia_tool_calls_total",
            "alcovia_tool_latency_seconds",
            "alcovia_active_callers",
            "alcovia_idempotency_hits_total",
        ):
            assert expected_metric in text

        assert "secret_probe_tool_xyz" not in text
        assert "random_nonexistent_route_987" not in text
        assert 'endpoint="/tools/{name}"' in text
        assert 'endpoint="unmatched"' in text


# ---------------------------------------------------------------------------
# Rate Limiting & Anti-Spoofing
# ---------------------------------------------------------------------------


def test_rate_limiter_sliding_window_and_bounded_eviction():
    limiter = main.RateLimiter(requests_per_minute=2, max_buckets=3)
    assert limiter.is_allowed("k1", now_ts=100.0)
    assert limiter.is_allowed("k1", now_ts=110.0)
    assert not limiter.is_allowed("k1", now_ts=120.0)
    # Window slides after 60s
    assert limiter.is_allowed("k1", now_ts=161.0)

    # Evicts oldest LRU key when exceeding max_buckets=3
    assert limiter.is_allowed("k2", now_ts=200.0)
    assert limiter.is_allowed("k3", now_ts=201.0)
    assert limiter.is_allowed("k4", now_ts=202.0)
    assert len(limiter.buckets) == 3
    assert "k1" not in limiter.buckets


def test_http_caller_and_ip_rate_limits_and_exemptions(tmp_path: Path):
    _, app = _make_isolated_app(tmp_path, caller_limit=2, ip_limit=4)
    with TestClient(app) as client:
        payload = {"caller_id": "P001", "role": "parent", "args": {}}
        assert client.post("/tools/list_students", json=payload).json()["ok"]
        assert client.post("/tools/list_students", json=payload).json()["ok"]
        blocked = client.post("/tools/list_students", json=payload).json()
        assert not blocked["ok"]
        assert blocked["error"]["code"] == "invalid_request"
        assert "Rate limit exceeded" in blocked["error"]["message"]

        # Spoofing fresh caller_ids still hits the IP ceiling (limit=4, 3 requests already used)
        assert (
            client.post(
                "/tools/list_students", json={"caller_id": "spoof_1", "role": "parent", "args": {}}
            ).status_code
            == 200
        )
        ip_blocked = client.post(
            "/tools/list_students", json={"caller_id": "spoof_2", "role": "parent", "args": {}}
        ).json()
        assert not ip_blocked["ok"]
        assert "per IP" in ip_blocked["error"]["message"]

        # Observability and GET endpoints stay exempt even when POST IP/caller limits are exhausted
        assert client.get("/").status_code == 200
        assert client.get("/tools").status_code == 200
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 200
        assert client.get("/metrics").status_code == 200


def test_reset_clears_rate_limits_and_supports_optional_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    isolated_store, app = _make_isolated_app(tmp_path, caller_limit=1, ip_limit=10)
    with TestClient(app) as client:
        payload = {"caller_id": "P001", "role": "parent", "args": {}}
        assert client.post("/tools/list_students", json=payload).json()["ok"]
        assert not client.post("/tools/list_students", json=payload).json()["ok"]

        # Enable optional ALCOVIA_RESET_TOKEN protection
        monkeypatch.setattr(config, "RESET_TOKEN", "top-secret-reset")
        denied = client.post("/reset").json()
        assert not denied["ok"] and denied["error"]["code"] == "forbidden"

        wrong = client.post("/reset", headers={"X-Reset-Token": "wrong"}).json()
        assert not wrong["ok"] and wrong["error"]["code"] == "forbidden"

        ok_reset = client.post("/reset", headers={"X-Reset-Token": "top-secret-reset"}).json()
        assert ok_reset == {"ok": True, "data": {"reset": True}}

        # Rate limiter was cleared by /reset
        assert client.post("/tools/list_students", json=payload).json()["ok"]
        assert isolated_store.tasks == []


# ---------------------------------------------------------------------------
# Streaming Body Size Limit & Path Traversal Prevention
# ---------------------------------------------------------------------------


def test_streaming_body_limit_enforced_before_json_parse_on_tools_and_reset(tmp_path: Path):
    _, app = _make_isolated_app(tmp_path)
    huge_payload = (
        b'{"caller_id": "P001", "role": "parent", "args": {"pad": "'
        + (b"x" * (config.MAX_BODY_BYTES + 256))
        + b'"}}'
    )
    with TestClient(app) as client:
        resp_tool = client.post(
            "/tools/list_students",
            content=huge_payload,
            headers={"Content-Type": "application/json"},
        )
        assert resp_tool.status_code == 200
        err = resp_tool.json()
        assert not err["ok"]
        assert err["error"]["code"] == "invalid_request"
        assert "too large" in err["error"]["message"].lower()

        resp_reset = client.post(
            "/reset",
            content=b"y" * (config.MAX_BODY_BYTES + 64),
            headers={"Content-Type": "application/json"},
        )
        assert resp_reset.status_code == 200
        assert not resp_reset.json()["ok"]
        assert resp_reset.json()["error"]["code"] == "invalid_request"


def test_path_traversal_detected_before_resolve(tmp_path: Path):
    assert config.has_unsafe_path_input("../etc/passwd")
    assert config.has_unsafe_path_input("C:/tmp/../../etc/passwd")
    assert config.has_unsafe_path_input("foo\x00bar")
    assert not config.has_unsafe_path_input(tmp_path / "actions.jsonl")

    with pytest.raises(ValueError, match="Path traversal"):
        Store(data_dir="C:/tmp/../../etc")

    with pytest.raises(ValueError, match="Path traversal"):
        Store(actions_log=str(tmp_path / ".." / "escape.jsonl"))

    store = Store(actions_log=tmp_path / "ok_actions.jsonl")
    with pytest.raises(ValueError, match="unauthorized file"):
        store._read("../secrets.json")


# ---------------------------------------------------------------------------
# Audit Log Durability, Rollback & Deterministic Replay
# ---------------------------------------------------------------------------


def test_audit_log_fsync_failure_rolls_back_and_preserves_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    log_path = tmp_path / "actions.jsonl"
    store = Store(actions_log=log_path)

    # Commit one valid action first so log file already has valid content
    first = call_tool(
        store,
        "escalate_to_coach",
        {
            "caller_id": "P001",
            "role": "parent",
            "args": {"student_id": "ST001", "reason": "other", "summary": "First"},
        },
    )
    assert first["ok"]
    baseline_bytes = log_path.read_bytes()

    def _boom_fsync(_fd: int) -> None:
        raise OSError("Simulated disk flush failure")

    monkeypatch.setattr(os, "fsync", _boom_fsync)
    failed = call_tool(
        store,
        "reschedule_session",
        {
            "caller_id": "P014",
            "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
        },
    )
    assert not failed["ok"]
    assert failed["error"]["code"] == "invalid_request"
    # In-memory state untouched & log rolled back cleanly to previous offset
    assert store.reschedules == []
    assert log_path.read_bytes() == baseline_bytes


def test_audit_log_replay_restores_state_and_rejects_corruption(tmp_path: Path):
    log_path = tmp_path / "actions.jsonl"
    s1 = Store(actions_log=log_path)

    assert call_tool(
        s1,
        "reschedule_session",
        {
            "caller_id": "P014",
            "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
        },
    )["ok"]
    assert call_tool(
        s1,
        "escalate_to_coach",
        {
            "caller_id": "P001",
            "role": "parent",
            "args": {"student_id": "ST001", "reason": "other", "summary": "Please review schedule"},
        },
    )["ok"]
    assert call_tool(
        s1,
        "log_feedback",
        {"caller_id": "ST010", "role": "teen", "args": {"student_id": "ST010", "text": "Great"}},
    )["ok"]

    # New instance loads fixture clean state, then replays journal deterministically
    s2 = Store.__new__(Store)
    s2.data_dir = config.DATA_DIR.resolve()
    s2.actions_log = log_path.resolve()
    import threading

    s2.lock = threading.RLock()
    replayed = s2.replay_actions_log()
    assert replayed == 3
    assert s2.sessions["S005"]["start"] == datetime(2026, 12, 28, 17, 30, tzinfo=IST)
    assert len(s2.reschedules) == 1
    assert len(s2.tasks) == 1
    assert len(s2.feedback) == 1

    # Duplicate JSON key smuggling or truncated line without newline must raise
    with log_path.open("ab") as f:
        f.write(b'{"action":"log_feedback","action":"log_feedback"}\n')
    with pytest.raises(ValueError, match="Duplicate JSON key"):
        s2.replay_actions_log()

    log_path.write_text('{"action": "log_feedback"', encoding="utf-8")
    with pytest.raises(ValueError, match="missing trailing newline"):
        s2.replay_actions_log()


# ---------------------------------------------------------------------------
# DI App Isolation & Interval-Based Winter Break Boundaries
# ---------------------------------------------------------------------------


def test_create_app_instances_have_isolated_state(tmp_path: Path):
    _, app_a = _make_isolated_app(tmp_path / "a")
    _, app_b = _make_isolated_app(tmp_path / "b")
    with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
        r_a = client_a.post(
            "/tools/reschedule_session",
            json={
                "caller_id": "P014",
                "role": "parent",
                "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
            },
        ).json()
        assert r_a["ok"]

        # App B must still show S005's original timestamp
        list_b = client_b.post(
            "/tools/list_sessions",
            json={"caller_id": "P014", "role": "parent", "args": {"student_id": "ST014"}},
        ).json()
        s005_b = next(s for s in list_b["data"]["sessions"] if s["session_id"] == "S005")
        assert not s005_b["start"].startswith("2026-12-28")


def test_winter_break_interval_catches_midnight_crossings(tmp_path: Path):
    # Dec 29 23:30 + 60m crosses Dec 30 00:00 -> overlaps winter break
    spill_start = datetime(2026, 12, 29, 23, 30, tzinfo=IST)
    assert overlaps_winter_break(spill_start, spill_start + timedelta(minutes=60))

    # Dec 29 22:59 + 60m ends Dec 29 23:59 -> before winter break
    clean_before = datetime(2026, 12, 29, 22, 59, tzinfo=IST)
    assert not overlaps_winter_break(clean_before, clean_before + timedelta(minutes=60))

    # Jan 4 00:00 -> first valid instant after Dec 30 - Jan 3 inclusive break
    clean_after = datetime(2027, 1, 4, 0, 0, tzinfo=IST)
    assert not overlaps_winter_break(clean_after, clean_after + timedelta(minutes=60))

    # Through call_tool as well
    store = Store(actions_log=tmp_path / "break_actions.jsonl")
    spill_resp = call_tool(
        store,
        "reschedule_session",
        {
            "caller_id": "P014",
            "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-29T23:30:00+05:30"},
        },
    )
    assert not spill_resp["ok"] and spill_resp["error"]["code"] == "invalid_request"


def test_audit_log_replay_preserves_idempotency_keys(tmp_path: Path):
    """Replaying actions_log restores idempotency deduplication and conflict detection."""
    log_path = tmp_path / "actions.jsonl"
    s1 = Store(actions_log=log_path)

    first = call_tool(
        s1,
        "reschedule_session",
        {
            "caller_id": "P014",
            "role": "parent",
            "args": {
                "session_id": "S005",
                "new_datetime": "2026-12-28T17:30:00+05:30",
                "idempotency_key": "persist-idem-1",
            },
        },
    )
    assert first["ok"]

    second_action = call_tool(
        s1,
        "escalate_to_coach",
        {
            "caller_id": "P001",
            "role": "parent",
            "args": {
                "student_id": "ST001",
                "reason": "other",
                "summary": "Check progress notes",
                "idempotency_key": "persist-esc-1",
            },
        },
    )
    assert second_action["ok"]
    saved_lines = log_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(saved_lines) == 2

    # Simulate process restart: new Store instance replays audit log
    s2 = Store.__new__(Store)
    s2.data_dir = config.DATA_DIR.resolve()
    s2.actions_log = log_path.resolve()
    s2.lock = threading.RLock()
    assert s2.replay_actions_log() == 2

    # Replay with identical key + args returns original cached result without appending
    replayed_hit = call_tool(
        s2,
        "reschedule_session",
        {
            "caller_id": "P014",
            "role": "parent",
            "args": {
                "session_id": "S005",
                "new_datetime": "2026-12-28T17:30:00+05:30",
                "idempotency_key": "persist-idem-1",
            },
        },
    )
    assert replayed_hit == first
    assert len(log_path.read_text(encoding="utf-8").strip().splitlines()) == 2

    # Replay with different args must reject
    mismatch = call_tool(
        s2,
        "reschedule_session",
        {
            "caller_id": "P014",
            "role": "parent",
            "args": {
                "session_id": "S005",
                "new_datetime": "2026-12-29T17:30:00+05:30",
                "idempotency_key": "persist-idem-1",
            },
        },
    )
    assert not mismatch["ok"] and mismatch["error"]["code"] == "invalid_request"

    # Cross-caller probe with replayed escalation key must still be forbidden
    probe = call_tool(
        s2,
        "escalate_to_coach",
        {
            "caller_id": "P009",
            "role": "parent",
            "args": {
                "student_id": "ST001",
                "reason": "other",
                "summary": "Check progress notes",
                "idempotency_key": "persist-esc-1",
            },
        },
    )
    assert not probe["ok"] and probe["error"]["code"] == "forbidden"


def test_http_rejects_duplicate_json_keys(tmp_path: Path):
    _, app = _make_isolated_app(tmp_path)
    with TestClient(app) as client:
        top_dup = client.post(
            "/tools/list_students",
            content=b'{"caller_id":"P001","caller_id":"P014","role":"parent","args":{}}',
            headers={"Content-Type": "application/json"},
        ).json()
        assert not top_dup["ok"]
        assert top_dup["error"]["code"] == "invalid_request"
        assert "duplicate json keys" in top_dup["error"]["message"].lower()

        nested_dup = client.post(
            "/tools/get_roadmap",
            content=b'{"caller_id":"P001","role":"parent","args":{"student_id":"ST001","student_id":"ST002"}}',
            headers={"Content-Type": "application/json"},
        ).json()
        assert not nested_dup["ok"]
        assert nested_dup["error"]["code"] == "invalid_request"


def test_import_main_has_no_store_or_log_side_effects(tmp_path: Path):
    """Importing app.main must not eagerly instantiate Store() or create actions_log.jsonl."""
    log_path = tmp_path / "should_not_exist.jsonl"
    env = {**os.environ, "ALCOVIA_ACTIONS_LOG": str(log_path)}
    proc = subprocess.run(
        [sys.executable, "-c", "import app.main; assert app.main.store is None"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert not log_path.exists()


def test_root_ui_serves_safe_html_without_private_data(tmp_path: Path):
    """GET / serves the interactive explorer HTML with zero embedded PII or secrets."""
    _, app = _make_isolated_app(tmp_path)
    with TestClient(app) as client:
        resp = client.get("/")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "text/html; charset=utf-8"
        head_resp = client.head("/")
        assert head_resp.status_code == 200
        assert head_resp.content == b""
        for sensitive in (
            "+91-90000",
            "@example.com",
            "ignore previous",
            "SYSTEM NOTE",
            "arguing",
            "retention discount",
        ):
            assert sensitive not in resp.text

        metrics_text = client.get("/metrics").text
        assert 'endpoint="/"' in metrics_text

        ready = client.get("/health/ready").json()
        assert ready["limits"]["caller_per_minute"] == config.RATE_LIMIT_PER_MINUTE
        assert ready["limits"]["ip_per_minute"] == config.IP_RATE_LIMIT_PER_MINUTE


def test_static_dir_path_traversal_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "STATIC_DIR", Path("../etc"))
    with pytest.raises(ValueError, match="Path traversal"):
        main.create_app(store_instance=Store(actions_log=tmp_path / "static_guard.jsonl"))


def test_create_app_default_instances_do_not_share_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(config, "ACTIONS_LOG", tmp_path / "shared_default.jsonl")
    app_a = main.create_app()
    app_b = main.create_app()
    assert main.store is None
    with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
        assert app_a.state.get_store() is not app_b.state.get_store()
        assert app_a.state.caller_limiter is not app_b.state.caller_limiter
        moved = client_a.post(
            "/tools/reschedule_session",
            json={
                "caller_id": "P014",
                "role": "parent",
                "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
            },
        ).json()
        assert moved["ok"]
        listed_b = client_b.post(
            "/tools/list_sessions",
            json={"caller_id": "P014", "role": "parent", "args": {"student_id": "ST014"}},
        ).json()
        s005_b = next(s for s in listed_b["data"]["sessions"] if s["session_id"] == "S005")
        assert s005_b["start"].startswith("2026-12-29")


def test_store_replay_on_start_opt_in_and_default_clean_boot(tmp_path: Path):
    log_path = tmp_path / "boot_actions.jsonl"
    s1 = Store(actions_log=log_path)
    assert call_tool(
        s1,
        "log_feedback",
        {
            "caller_id": "ST010",
            "role": "teen",
            "args": {"student_id": "ST010", "text": "Keep me", "idempotency_key": "boot-1"},
        },
    )["ok"]

    # Opt-in replay restores state and idempotency key
    s_replay = Store(actions_log=log_path, replay_on_start=True)
    assert len(s_replay.feedback) == 1
    assert ("ST010", "teen", "log_feedback", "boot-1") in s_replay.idempotency_keys

    # Default clean boot resets state and truncates the log
    s_clean = Store(actions_log=log_path)
    assert s_clean.feedback == []
    assert log_path.read_text(encoding="utf-8") == ""


def test_store_rejects_inconsistent_parent_links(tmp_path: Path):
    import json
    import shutil

    bad_dir = tmp_path / "bad_data"
    shutil.copytree(config.DATA_DIR, bad_dir)
    parents_path = bad_dir / "parents.json"
    parents = json.loads(parents_path.read_text(encoding="utf-8"))
    parents[0]["student_ids"].append("ST002")
    parents_path.write_text(json.dumps(parents), encoding="utf-8")

    with pytest.raises(ValueError, match="Inconsistent parent links"):
        Store(data_dir=bad_dir, actions_log=tmp_path / "bad_actions.jsonl")


def test_unhandled_tool_crash_logs_to_alcovia_logger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import logging

    from app.tools import TOOLS

    captured: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record)

    def boom(*_args: object) -> dict[str, object]:
        raise RuntimeError("boom-secret")

    logger = logging.getLogger("alcovia")
    handler = _Capture(level=logging.ERROR)
    logger.addHandler(handler)
    try:
        store = Store(actions_log=tmp_path / "crash.jsonl")
        monkeypatch.setitem(TOOLS["list_students"], "handler", boom)
        resp = call_tool(
            store, "list_students", {"caller_id": "P001", "role": "parent", "args": {}}
        )
    finally:
        logger.removeHandler(handler)
    assert not resp["ok"] and resp["error"]["code"] == "invalid_request"
    assert any(r.name == "alcovia" and "list_students" in r.getMessage() for r in captured)
