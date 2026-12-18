import pytest

from app.store import Store


@pytest.fixture
def store(tmp_path):
    """A fresh dataset and a throwaway action log for every test."""
    return Store(actions_log=tmp_path / "actions_log.jsonl")


@pytest.fixture
def call(store):
    """call(tool, caller_id, role, **args) -> response envelope."""
    from app.tools import call_tool

    def _call(tool, caller_id, role, /, **args):
        return call_tool(store, tool, {"caller_id": caller_id, "role": role, "args": args})

    return _call


@pytest.fixture
def client(store, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main

    monkeypatch.setattr(main, "store", store)
    return TestClient(main.app, raise_server_exceptions=False)  # see what a real caller sees: a 500, not a traceback
