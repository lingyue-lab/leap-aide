"""Give-up monitor tests (issue #92, scenario 1)."""
import contextlib
import pathlib
import threading
import time

REPO_ROOT = pathlib.Path(__file__).parent.parent.resolve()
import sys
sys.path.insert(0, str(REPO_ROOT))

import pytest
import tools.approval
from app.api.config import ReplayableStream
from app.api import streaming
from app.api.stream_manager import filter_replay_history


def _wait_for_marker(stream, aid, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hits = [d for e, d in stream.replay()
                if e == "approval_resolved" and (d or {}).get("approval_id") == aid]
        if hits:
            return hits
        time.sleep(0.01)
    return []


def _wait_registry_drained(timeout=2.0):
    deadline = time.monotonic() + timeout
    while streaming._active_giveup_monitors and time.monotonic() < deadline:
        time.sleep(0.01)
    return not streaming._active_giveup_monitors


def _register_current_stream(session_id, stream):
    """Register *stream* as the session's CURRENT stream in stream_manager.

    Mirrors what begin_stream() does, without the notify side effect.
    """
    sm = streaming.stream_manager
    stream_id = f"giveup-test-{session_id}"
    with sm._lock:
        sm._streams[stream_id] = stream
        sm._session_streams[session_id] = stream_id
    return stream_id


def _unregister_current_stream(stream_id):
    streaming.stream_manager.cleanup_by_stream_id(stream_id)


@pytest.fixture
def fast_monitor(monkeypatch):
    monkeypatch.setattr(streaming, "_APPROVAL_GIVEUP_POLL_S", 0.01)
    monkeypatch.setattr(streaming, "_APPROVAL_GIVEUP_MARGIN_S", 0.05)
    monkeypatch.setattr(tools.approval, "_get_approval_timeout", lambda: 0)


def test_giveup_stamp_when_entry_disappears(fast_monitor, monkeypatch):
    monkeypatch.setattr(tools.approval, "list_gateway_approvals", lambda sid: [])
    q, cancel = ReplayableStream(), threading.Event()
    streaming._start_approval_giveup_monitor(
        q, q.put, "s1", {"approval_id": "a1", "request_id": "r1"}, cancel)
    hits = _wait_for_marker(q, "a1")
    assert hits and hits[0]["reason"] == "timeout"


def test_no_stamp_when_respond_marker_already_present(fast_monitor, monkeypatch):
    q = ReplayableStream()
    q.put("approval_resolved", {"approval_id": "a1"})  # respond got there first
    monkeypatch.setattr(tools.approval, "list_gateway_approvals", lambda sid: [])
    streaming._start_approval_giveup_monitor(
        q, q.put, "s1", {"approval_id": "a1", "request_id": "r1"}, threading.Event())
    time.sleep(0.1)
    hits = [d for e, d in q.replay()
            if e == "approval_resolved" and (d or {}).get("approval_id") == "a1"]
    assert len(hits) == 1  # no second, no timeout-reason stamp


def test_cancel_stops_monitor_without_stamp(fast_monitor, monkeypatch):
    monkeypatch.setattr(tools.approval, "list_gateway_approvals", lambda sid: [])
    q, cancel = ReplayableStream(), threading.Event()
    cancel.set()
    streaming._start_approval_giveup_monitor(
        q, q.put, "s1", {"approval_id": "a1", "request_id": "r1"}, cancel)
    time.sleep(0.1)
    assert not any(e == "approval_resolved" for e, _ in q.replay())
    deadline = time.monotonic() + 1.0
    while streaming._active_giveup_monitors and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not streaming._active_giveup_monitors  # registry drained, no leak


def test_stamp_when_queue_eventually_empties(fast_monitor, monkeypatch):
    # No request_id: only an empty queue counts as disappearance; a foreign
    # entry keeps the monitor alive, and once it leaves the stamp lands.
    monkeypatch.setattr(streaming, "_APPROVAL_GIVEUP_MARGIN_S", 1.0)
    monkeypatch.setattr(tools.approval, "list_gateway_approvals",
                        lambda sid: [{"request_id": "other"}])
    q, cancel = ReplayableStream(), threading.Event()
    streaming._start_approval_giveup_monitor(q, q.put, "s1", {"approval_id": "a2"}, cancel)
    time.sleep(0.03)
    assert not any((d or {}).get("approval_id") == "a2" for e, d in q.replay()
                   if e == "approval_resolved")  # not stamped while queue non-empty
    monkeypatch.setattr(tools.approval, "list_gateway_approvals", lambda sid: [])
    hits = _wait_for_marker(q, "a2")
    assert hits and hits[0]["reason"] == "timeout"


def test_no_stamp_while_entry_alive_at_deadline(fast_monitor, monkeypatch):
    # Deadline reached while the entry still exists: exit without stamping,
    # never kill a live approval.
    monkeypatch.setattr(tools.approval, "list_gateway_approvals",
                        lambda sid: [{"request_id": "r3"}])
    q, cancel = ReplayableStream(), threading.Event()
    streaming._start_approval_giveup_monitor(
        q, q.put, "s1", {"approval_id": "a3", "request_id": "r3"}, cancel)
    time.sleep(0.2)  # margin is 0.05s: monitor must have exited by now
    assert not any(e == "approval_resolved" for e, _ in q.replay())
    assert not streaming._active_giveup_monitors


def test_duplicate_start_is_deduped(fast_monitor, monkeypatch):
    monkeypatch.setattr(streaming, "_APPROVAL_GIVEUP_MARGIN_S", 1.0)
    monkeypatch.setattr(tools.approval, "list_gateway_approvals",
                        lambda sid: [{"request_id": "r1"}])
    q, cancel = ReplayableStream(), threading.Event()
    args = (q, q.put, "s1", {"approval_id": "a1", "request_id": "r1"}, cancel)
    streaming._start_approval_giveup_monitor(*args)
    streaming._start_approval_giveup_monitor(*args)
    assert len(streaming._active_giveup_monitors) == 1
    cancel.set()
    deadline = time.monotonic() + 1.0
    while streaming._active_giveup_monitors and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not streaming._active_giveup_monitors


def test_timeout_marker_filters_replay():
    history = [
        ("approval", {"approval_id": "a1", "command": "curl evil"}),
        ("approval_resolved", {"approval_id": "a1", "reason": "timeout"}),
    ]
    assert filter_replay_history(history) == []


# ── Fix round 1 (review findings I1/I2/I3) ─────────────────────────────────

def test_monitor_survives_list_gateway_approvals_raising(fast_monitor, monkeypatch):
    """I1: a throwing list_gateway_approvals must not kill the monitor thread.

    The monitor exists to guarantee a give-up is recorded, so an
    unexpected error from the approval module must be swallowed (and
    logged at debug level) instead of escaping the thread body.
    """
    calls = {"n": 0}

    def _boom(sid):
        calls["n"] += 1
        raise RuntimeError("unknown session key")
    monkeypatch.setattr(tools.approval, "list_gateway_approvals", _boom)
    crashes = []
    monkeypatch.setattr(threading, "excepthook", crashes.append)
    q, cancel = ReplayableStream(), threading.Event()
    streaming._start_approval_giveup_monitor(
        q, q.put, "s-i1", {"approval_id": "a1", "request_id": "r1"}, cancel)
    time.sleep(0.2)
    # No unhandled exception escaped the monitor thread.
    assert not crashes, f"monitor thread crashed: {crashes}"
    assert calls["n"] >= 1
    # Liveness could not be confirmed, so nothing was stamped.
    assert not any(e == "approval_resolved" for e, _ in q.replay())
    # The registry entry is drained on every exit path.
    assert _wait_registry_drained(), "monitor thread left its registry entry"


def test_monitor_survives_list_gateway_approvals_raising_in_grace(
        fast_monitor, monkeypatch):
    """I1 (grace re-check): the second poll must be guarded too.

    The first poll succeeds and reports the entry gone; the grace poll
    then raises.  An unguarded grace poll would kill the thread before
    the stamp is written.
    """
    calls = {"n": 0}

    def _maybe_boom(sid):
        calls["n"] += 1
        if calls["n"] == 1:
            return []
        raise RuntimeError("backend error on second poll")
    monkeypatch.setattr(tools.approval, "list_gateway_approvals", _maybe_boom)
    crashes = []
    monkeypatch.setattr(threading, "excepthook", crashes.append)
    q, cancel = ReplayableStream(), threading.Event()
    streaming._start_approval_giveup_monitor(
        q, q.put, "s-i1-grace", {"approval_id": "a1", "request_id": "r1"}, cancel)
    time.sleep(0.3)
    # Thread survived the raising grace poll: no crash escaped the thread.
    assert not crashes, f"monitor thread crashed: {crashes}"
    # Liveness could not be confirmed, so nothing was stamped.
    assert not any(e == "approval_resolved" for e, _ in q.replay())
    assert _wait_registry_drained()


def test_respond_marker_on_current_stream_suppresses_stamp(fast_monitor, monkeypatch):
    """I2: the respond marker is written to the session's CURRENT stream.

    A reconnect starts a NEW stream, so the marker lands there while the
    captured turn-start stream stays empty.  The monitor must read the
    current stream, else it stamps a duplicate timeout for an approval
    the user already answered.
    """
    monkeypatch.setattr(tools.approval, "list_gateway_approvals", lambda sid: [])
    old_q = ReplayableStream()          # stream captured at turn start
    current_q = ReplayableStream()      # stream of the current (new) turn
    stream_id = _register_current_stream("s-i2", current_q)
    try:
        current_q.put("approval_resolved", {"approval_id": "a1"})  # respond
        streaming._start_approval_giveup_monitor(
            old_q, old_q.put, "s-i2", {"approval_id": "a1", "request_id": "r1"},
            threading.Event())
        time.sleep(0.3)
        # The current stream keeps exactly the respond marker: the monitor
        # saw it and must not stamp a second, duplicate approval_resolved.
        hits = [d for e, d in current_q.replay()
                if e == "approval_resolved" and (d or {}).get("approval_id") == "a1"]
        assert len(hits) == 1, f"expected only the respond marker, got {hits}"
        assert "reason" not in hits[0], "timeout stamp duplicated the respond"
        # The stale captured stream must not receive a stamp either.
        assert not any(e == "approval_resolved" for e, _ in old_q.replay())
    finally:
        _unregister_current_stream(stream_id)


def test_stamp_reaches_current_stream_not_closed_turn_stream(
        fast_monitor, monkeypatch):
    """I3: the stamp must land on the session's CURRENT stream.

    The turn-start stream is closed when the agent turn ends, and
    ReplayableStream.put silently drops events on a closed stream — so
    the stamp would be lost.  Resolving the current stream at stamp time
    keeps the give-up record.
    """
    monkeypatch.setattr(tools.approval, "list_gateway_approvals", lambda sid: [])
    old_q = ReplayableStream()          # turn-start stream, now closed
    old_q.put("approval", {"approval_id": "a1"})
    old_q.close()                       # turn ended: puts are dropped
    current_q = ReplayableStream()      # session's current stream
    stream_id = _register_current_stream("s-i3", current_q)
    try:
        streaming._start_approval_giveup_monitor(
            old_q, old_q.put, "s-i3", {"approval_id": "a1", "request_id": "r1"},
            threading.Event())
        hits = _wait_for_marker(current_q, "a1")
        assert hits and hits[0]["reason"] == "timeout"
        # The closed turn stream must NOT carry the stamp (put is a no-op).
        assert not any(e == "approval_resolved" for e, _ in old_q.replay())
    finally:
        _unregister_current_stream(stream_id)


def test_falls_back_to_captured_stream_when_no_current_stream(
        fast_monitor, monkeypatch):
    """No current stream registered: the captured turn stream is used."""
    monkeypatch.setattr(tools.approval, "list_gateway_approvals", lambda sid: [])
    q, cancel = ReplayableStream(), threading.Event()
    streaming._start_approval_giveup_monitor(
        q, q.put, "s-no-current", {"approval_id": "a1", "request_id": "r1"}, cancel)
    hits = _wait_for_marker(q, "a1")
    assert hits and hits[0]["reason"] == "timeout"
