"""Delegated subagent sessions are validated against state.db on every read.

A delegated child session is written to state.db by the child agent process.
The WebUI caches the Session object but cannot observe those writes directly.
get_session() therefore compares a cheap watermark (message_count / ended_at /
rewind_count / MAX(message_id)) with the one stamped when the object was loaded
and reloads only when the child has written something. This keeps reads current
at the moment they happen, without polling, and without touching WebUI-owned
sessions (whose in-process object carries runtime state and is authoritative).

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
    reopen_session_if_ended,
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
    # The default hermes-home path is captured at import time, so the env vars
    # above alone do not redirect the singleton. Point it at a per-test file.
    monkeypatch.setattr(
        models, "_resolve_state_db_path", lambda: tmp_path / "state.db"
    )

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


def _seed_child(db):
    db.create_session("parent_1", "webui")
    db.create_session("child_1", "webui", parent_session_id="parent_1")
    db.append_message("child_1", "user", "goal", timestamp=1000.0)
    db.append_message("child_1", "assistant", "working", timestamp=1001.0)


def test_delegated_child_read_reflects_child_process_writes():
    db = _get_session_db()
    assert db is not None, "test state.db unavailable"
    _seed_child(db)

    # First read populates the WebUI process's SESSIONS cache.
    cached = get_session("child_1")
    assert len(cached.messages) == 2

    # The child process keeps writing while the WebUI holds the cache: this is
    # the terminal tool call that used to vanish from the session view.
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
    assert fresh is not cached
    assert len(fresh.messages) == 4
    assert fresh.messages[-1]["role"] == "tool"
    assert fresh.messages[-1]["tool_name"] == "terminal"
    assert fresh.messages[-1]["tool_call_id"] == "call_1"


def test_unchanged_delegated_read_hits_cache_without_reload(monkeypatch):
    db = _get_session_db()
    assert db is not None, "test state.db unavailable"
    _seed_child(db)

    first = get_session("child_1")
    assert first._db_version is not None

    loads = []
    orig_load = models.Session.load

    def _spy_load(cls, sid):
        loads.append(sid)
        return orig_load(sid)

    monkeypatch.setattr(models.Session, "load", classmethod(_spy_load))
    notifies = []
    monkeypatch.setattr(
        models, "_notify_session_event", lambda *a, **k: notifies.append(a)
    )

    second = get_session("child_1")

    assert second is first
    assert models.SESSIONS["child_1"] is first
    assert loads == []
    assert notifies == []


def test_ended_at_change_reloads_cache():
    db = _get_session_db()
    assert db is not None, "test state.db unavailable"
    _seed_child(db)

    first = get_session("child_1")
    db.end_session("child_1", "completed")
    fresh = get_session("child_1")

    assert fresh is not first
    assert getattr(fresh, "ended_at", None) is not None


def test_reopen_then_append_reloads_cache():
    db = _get_session_db()
    assert db is not None, "test state.db unavailable"
    _seed_child(db)

    first = get_session("child_1")
    db.end_session("child_1", "completed")
    ended = get_session("child_1")
    assert getattr(ended, "ended_at", None) is not None

    db.reopen_session("child_1")
    db.append_message("child_1", "user", "again", timestamp=1004.0)

    reopened = get_session("child_1")
    assert reopened is not ended
    assert getattr(reopened, "ended_at", None) is None
    assert reopened.messages[-1]["content"] == "again"


def test_same_count_replace_is_detected():
    """A replace that keeps message_count unchanged is caught by MAX(message id)."""
    db = _get_session_db()
    assert db is not None, "test state.db unavailable"
    _seed_child(db)

    first = get_session("child_1")
    db.replace_messages(
        "child_1",
        [
            {"role": "user", "content": "new-1", "timestamp": 2000.0},
            {"role": "assistant", "content": "new-2", "timestamp": 2001.0},
        ],
    )

    fresh = get_session("child_1")
    assert fresh is not first
    assert len(fresh.messages) == 2
    assert fresh.messages[0]["content"] == "new-1"


def test_metadata_only_does_not_evict_stale_cache():
    db = _get_session_db()
    assert db is not None, "test state.db unavailable"
    _seed_child(db)

    full = get_session("child_1")
    # Unchanged metadata read is served from the cached full object.
    assert get_session("child_1", metadata_only=True) is full

    db.append_message("child_1", "assistant", "new", timestamp=1002.0)
    meta = get_session("child_1", metadata_only=True)

    assert meta is not full
    assert meta.messages == []
    # The stale full entry stays cached for the next full read.
    assert models.SESSIONS["child_1"] is full

    fresh = get_session("child_1")
    assert len(fresh.messages) == 3


def test_placeholder_served_until_row_exists_then_upgraded_on_read():
    placeholder = Session(
        session_id="placeholder_1",
        title="goal",
        parent_session_id="parent_1",
    )
    placeholder._is_placeholder = True
    placeholder.messages = [{"role": "user", "content": "goal"}]
    with models.LOCK:
        models.SESSIONS["placeholder_1"] = placeholder

    # No DB row yet: the memory stub is served as-is.
    assert get_session("placeholder_1") is placeholder

    db = _get_session_db()
    assert db is not None, "test state.db unavailable"
    db.create_session("parent_1", "webui")
    db.create_session("placeholder_1", "webui", parent_session_id="parent_1")
    db.append_message("placeholder_1", "user", "goal", timestamp=1000.0)

    fresh = get_session("placeholder_1")
    assert fresh is not placeholder
    assert not getattr(fresh, "_is_placeholder", False)
    assert len(fresh.messages) == 1


def test_db_unavailable_fails_open_to_cache(monkeypatch):
    db = _get_session_db()
    assert db is not None, "test state.db unavailable"
    _seed_child(db)

    cached = get_session("child_1")
    monkeypatch.setattr(models, "_get_session_db", lambda: None)

    assert get_session("child_1") is cached


def test_deleted_row_raises_keyerror():
    db = _get_session_db()
    assert db is not None, "test state.db unavailable"
    _seed_child(db)

    get_session("child_1")
    db.delete_session("child_1")

    with pytest.raises(KeyError):
        get_session("child_1")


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


def test_reopen_session_if_ended_only_when_ended(monkeypatch):
    db = _get_session_db()
    assert db is not None, "test state.db unavailable"
    db.create_session("plain_1", "webui")
    db.append_message("plain_1", "user", "hi", timestamp=2000.0)

    calls = []
    real_reopen = db.reopen_session

    def _spy_reopen(sid):
        calls.append(sid)
        return real_reopen(sid)

    monkeypatch.setattr(db, "reopen_session", _spy_reopen)

    assert reopen_session_if_ended("plain_1") is False
    assert calls == []

    db.end_session("plain_1", "agent_close")
    assert reopen_session_if_ended("plain_1") is True
    assert calls == ["plain_1"]
    assert db.get_session("plain_1")["ended_at"] is None
