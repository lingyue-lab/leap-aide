"""Deferred child close must emit the terminal 'done' event (issue #121).

A delegated child session ends through _deferred_end_stream -> poll ->
_close_child_stream -> stream_manager.end_stream().  ReplayableStream.close()
sends only a None sentinel, which the WS drain loop (ws_events._drain_queue)
drops on the floor, while the class docstring promises that "The 'done' event
(sent by the agent thread) is the sole completion signal for the frontend".
The child close path never produced one, so the frontend kept
_session_states[childId].streaming at true forever: switching to the finished
child took the live-stream branch in ChatInterface and rendered the stale
StreamManager buffer instead of loading the persisted messages (a hard
refresh recovered because a fresh page has no StreamManager state).

No server fixture: state.db, the clock and the poll wait are faked so the
60 s poll runs without waiting out a single tick.
"""
import queue
import sqlite3
import time

import pytest

# app.api first: importing app.api.config appends the hermes-agent dir to
# sys.path (same convention as test_stop_scopes.py).
from app.api import streaming
from app.api.models import LOCK as SESSIONS_LOCK, SESSIONS, Session
from app.api.stream_manager import stream_manager

CHILD_ID = "20261210_072_deferred_done"


class _FastClock:
    """Clock whose sleep() returns immediately (the poll must not wait)."""

    def time(self):
        return time.time()

    def monotonic(self):
        return time.monotonic()

    def sleep(self, _seconds):
        pass


def _wait_stream_closed(session_id: str, timeout: float = 10.0) -> bool:
    """Block (real time) until the deferred poll thread has closed the stream."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if stream_manager.get_stream(session_id) is None:
            return True
        time.sleep(0.01)
    return False


def _drain(q) -> list:
    """Drain a subscriber queue into a list (None sentinel kept as-is)."""
    items = []
    while True:
        try:
            items.append(q.get_nowait())
        except queue.Empty:
            break
    return items


@pytest.fixture
def deferred_child(tmp_path, monkeypatch):
    """A child stream that the deferred path will close.

    state.db already carries ended_at for the child (the agent's close()
    has run and every message is persisted) — exactly the condition the
    poll looks for — so the first poll tick closes the stream.
    """
    db_path = tmp_path / "state.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, ended_at REAL)")
    conn.execute("INSERT INTO sessions (id, ended_at) VALUES (?, ?)", (CHILD_ID, 1.0))
    conn.commit()
    conn.close()

    # The poll resolves its state.db through profiles.get_active_hermes_home();
    # point it (and the env fallback) at the temp home.
    monkeypatch.setattr(
        "app.api.profiles.get_active_hermes_home", lambda: str(tmp_path)
    )
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    # sleep() must not burn the 60 x 1s poll budget.
    monkeypatch.setattr(streaming, "time", _FastClock())

    # Register the child the way the subagent.start branch does: a real
    # Session in SESSIONS plus its own ReplayableStream.
    child = Session(
        session_id=CHILD_ID,
        title="deferred done child",
        messages=[{"role": "user", "content": "do the thing", "timestamp": 1.0}],
    )
    child.is_subagent_session = True
    child.source_tag = "subagent"
    with SESSIONS_LOCK:
        SESSIONS[CHILD_ID] = child
    assert stream_manager.begin_stream(child) is not None
    stream = stream_manager.get_stream(CHILD_ID)
    assert stream is not None
    subscriber = stream.subscribe()

    yield type(
        "Env",
        (),
        {"child": child, "stream": stream, "subscriber": subscriber},
    )()

    with SESSIONS_LOCK:
        SESSIONS.pop(CHILD_ID, None)
    with stream_manager._lock:
        removed = stream_manager._session_streams.pop(CHILD_ID, None)
        if removed:
            stream_manager._streams.pop(removed, None)
    streaming.clear_session_stopped(CHILD_ID)


def test_deferred_close_emits_done_before_stream_closes(deferred_child):
    """The deferred path must push 'done' before end_stream() closes the stream."""
    streaming._deferred_end_stream(CHILD_ID)

    assert _wait_stream_closed(CHILD_ID), "deferred poll never closed the stream"
    env = deferred_child

    # 1. The completion signal survives in the replay history (close() must
    #    not erase it — this is what a later subscribe replays).
    events = [event for event, _data in env.stream.replay()]
    assert "done" in events, f"deferred close never emitted done; events={events}"

    # 2. A live subscriber receives 'done' BEFORE the close sentinel, so the
    #    WS drain loop forwards it instead of breaking on the sentinel.
    items = _drain(env.subscriber)
    kinds = [item if item is None else item[0] for item in items]
    assert "done" in kinds, f"subscriber got no done; got {kinds}"
    assert kinds.index("done") < kinds.index(None), (
        "done must be queued before the close sentinel"
    )

    # 3. Payload mirrors the main-session done: {'session': ..., 'usage': ...}
    #    (the frontend's case 'done' reads data.usage / data.session).
    payload = [item[1] for item in items if item and item[0] == "done"][-1]
    assert "session" in payload and "usage" in payload, payload
    assert payload["session"]["session_id"] == CHILD_ID
    assert payload["session"]["messages"] == env.child.messages
    assert payload["usage"] == {"input_tokens": 0, "output_tokens": 0,
                                "estimated_cost": 0}


def test_deferred_close_leaves_stop_marker_and_starts_no_turn(deferred_child):
    """A stopped child stays stopped: the close-time done is a frontend
    completion signal only — it must not clear the stop marker (the drop
    gate in the drain path stays authoritative) nor begin a new stream."""
    streaming.mark_session_stopped(CHILD_ID)
    try:
        streaming._deferred_end_stream(CHILD_ID)

        assert _wait_stream_closed(CHILD_ID), "deferred poll never closed the stream"
        # No revival: the stop marker survives and no new stream was begun.
        assert streaming.session_is_stopped(CHILD_ID) is True
        assert stream_manager.get_stream(CHILD_ID) is None
        # The signal itself is still emitted so a frontend stuck on
        # streaming=true can settle either way.
        events = [event for event, _data in deferred_child.stream.replay()]
        assert "done" in events
    finally:
        streaming.clear_session_stopped(CHILD_ID)


def test_deferred_close_without_state_db_still_emits_done(deferred_child):
    """The no-state.db fallback (immediate close) must emit done too."""
    import pathlib

    # Remove the temp state.db the fixture created: the poll then falls back
    # to an immediate close instead of polling.
    from app.api.profiles import get_active_hermes_home

    db_path = pathlib.Path(get_active_hermes_home()) / "state.db"
    db_path.unlink()

    streaming._deferred_end_stream(CHILD_ID)

    assert _wait_stream_closed(CHILD_ID), "deferred poll never closed the stream"
    events = [event for event, _data in deferred_child.stream.replay()]
    assert "done" in events, f"fallback close never emitted done; events={events}"
