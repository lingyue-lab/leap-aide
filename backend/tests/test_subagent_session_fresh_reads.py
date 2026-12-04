"""Delegated subagent sessions must be read from state.db, not the WebUI cache.

A delegated child session is written to state.db by the child agent process.
The WebUI process's cached Session object is never updated as the child works,
so serving it froze the transcript at first-load time. Because the
end-of-stream cache reload is best-effort (exceptions are swallowed), one
failed reload left the stale snapshot visible forever — the "newest tool call
disappears after refreshFromBackend" bug in the subagent session view.

These tests isolate HERMES_HOME / state.db per test (same pattern as
test_issue856_session_streaming_state.py) and exercise get_session() directly.
"""

import pytest

import app.api.models as models
from app.api.models import (
    Session,
    _close_session_db,
    _get_session_db,
    get_session,
)


@pytest.fixture(autouse=True)
def _isolate_state(tmp_path, monkeypatch):
    """Per-test state.db + SESSION_DIR isolation, resetting the models cache."""
    fake_home = tmp_path / "hermes_home"
    fake_home.mkdir()
    session_dir = tmp_path / "sessions"
    session_dir.mkdir()

    monkeypatch.setenv("HERMES_HOME", str(fake_home))
    monkeypatch.setenv("HERMES_BASE_HOME", str(fake_home))
    monkeypatch.setattr(models, "SESSION_DIR", session_dir)
    monkeypatch.setattr(models, "SESSION_INDEX_FILE", session_dir / "_index.json")

    try:
        _close_session_db()
    except BaseException:
        pass
    with models.LOCK:
        models.SESSIONS.clear()

    yield

    try:
        _close_session_db()
    except BaseException:
        pass
    with models.LOCK:
        models.SESSIONS.clear()


def _seed_child_mid_run(db):
    db.create_session("parent_1", "webui")
    db.create_session("child_1", "webui", parent_session_id="parent_1")
    db.append_message("child_1", "user", "goal", timestamp=1000.0)
    db.append_message("child_1", "assistant", "working", timestamp=1001.0)


def test_delegated_child_read_reflects_child_process_writes():
    db = _get_session_db()
    assert db is not None, "test state.db unavailable"
    _seed_child_mid_run(db)

    # First read populates the WebUI process's SESSIONS cache.
    cached = get_session("child_1")
    assert len(cached.messages) == 2

    # The child process keeps writing while the WebUI process holds the cache:
    # this is the terminal tool call that used to vanish from the session view.
    db.append_message(
        "child_1", "assistant", "calling terminal", timestamp=1002.0
    )
    db.append_message(
        "child_1",
        "tool",
        "grep output",
        tool_name="terminal",
        tool_call_id="call_1",
        timestamp=1003.0,
    )

    fresh = get_session("child_1")
    assert len(fresh.messages) == 4
    assert fresh.messages[-1]["role"] == "tool"
    assert fresh.messages[-1]["tool_name"] == "terminal"
    assert fresh.messages[-1]["tool_call_id"] == "call_1"


def test_placeholder_child_still_served_from_memory():
    """A not-yet-persisted placeholder must not force a DB load (would 404)."""
    placeholder = Session(
        session_id="placeholder_1",
        title="goal",
        parent_session_id="parent_1",
    )
    placeholder._is_placeholder = True
    placeholder.messages = [{"role": "user", "content": "goal"}]
    with models.LOCK:
        models.SESSIONS["placeholder_1"] = placeholder

    got = get_session("placeholder_1")

    assert got is placeholder
    assert got.messages == placeholder.messages


def test_webui_owned_session_keeps_in_process_cache():
    """Sessions this process owns stay cached — the live stream is authoritative."""
    db = _get_session_db()
    assert db is not None, "test state.db unavailable"
    db.create_session("plain_1", "webui")
    db.append_message("plain_1", "user", "hi", timestamp=2000.0)
    db.append_message("plain_1", "assistant", "hello", timestamp=2001.0)

    first = get_session("plain_1")
    db.append_message("plain_1", "assistant", "more", timestamp=2002.0)
    second = get_session("plain_1")

    assert second is first
    # The in-process Session is the authority for WebUI-owned sessions; its
    # message list is updated by the streaming path, not by re-reading the DB.
    assert len(second.messages) == 2
