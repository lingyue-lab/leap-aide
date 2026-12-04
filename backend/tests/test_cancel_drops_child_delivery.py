"""Unit tests for dropping the completions of a session the user stopped (#121).

The user pressed Stop on session A while a delegated child was still
running.  The child finishes afterwards and its completion must NOT be
delivered to A any more -- A would light up again and start a new turn.

No server fixture: the registry, the queue, the delegation claim helpers,
the stream manager and threading are all faked so a single drain tick can
be driven synchronously and its call order asserted.
"""
import queue
import time
from types import SimpleNamespace

import pytest

# app.api first: importing app.api.config appends the hermes-agent dir to
# sys.path, which is what makes the `tools.*` imports below resolve.
from app.api import streaming
from app.api.streaming import _drain_process_notifications_for_session

import tools.async_delegation as async_delegation
import tools.process_registry as process_registry_module

SESSION_ID = "sess-stopped"
OTHER_SESSION_ID = "sessother"
DELEGATION_ID = "deleg-aaaa"


class FakeSession:
    def __init__(self, session_id=SESSION_ID):
        self.session_id = session_id
        self.model = "@test:model"  # keeps the model-normalisation branch a no-op
        self.workspace = "/tmp/ws"
        self._process_loop_last_active = 0.0


class RecordingQueue(queue.Queue):
    """queue.Queue that records every put() as a "requeue" call."""

    def __init__(self, calls):
        super().__init__()
        self.calls = calls

    def put(self, item, block=True, timeout=None):
        self.calls.append("requeue")
        return super().put(item, block, timeout)


class FakeRegistry:
    def __init__(self, calls, events=()):
        self.calls = calls
        self.completion_queue = RecordingQueue(calls)
        for evt in events:
            queue.Queue.put(self.completion_queue, evt)  # seed without recording
        self.drain_calls = []

    def drain_notifications(self, session_key="", owns_event=None, **kwargs):
        self.calls.append("drain")
        self.drain_calls.append(session_key)
        drained = []
        foreign = []
        while not self.completion_queue.empty():
            evt = self.completion_queue.get_nowait()
            if owns_event is None or owns_event(evt):
                drained.append((evt, f"msg:{evt.get('delegation_id')}"))
            else:
                foreign.append(evt)
        for evt in foreign:
            # Unrecorded put: leaving another session's event queued is not a
            # requeue, and must not show up in the call order.
            queue.Queue.put(self.completion_queue, evt)
        return drained


class FakeStreamManager:
    def __init__(self, calls, busy_stream_id=None, begin_result="sid-1234"):
        self.calls = calls
        self.busy_stream_id = busy_stream_id
        self.begin_result = begin_result

    def get_stream_id(self, session_id):
        self.calls.append("get_stream_id")
        return self.busy_stream_id

    def get_stream_by_id(self, stream_id):
        self.calls.append("get_stream_by_id")
        return None

    def begin_stream(self, session):
        self.calls.append("begin_stream")
        return self.begin_result

    def cleanup_by_stream_id(self, stream_id):
        self.calls.append("cleanup")

    def end_stream(self, session, stream_id=None):
        self.calls.append("end_stream")


class FakeThread:
    def __init__(self, calls, target=None, args=(), daemon=None, name=None):
        self.calls = calls
        self.target = target
        self.args = args
        self.daemon = daemon
        self.name = name
        self.start_calls = 0

    def start(self):
        self.calls.append("thread_start")
        self.start_calls += 1


class FakeThreading:
    def __init__(self, calls):
        self.calls = calls
        self.created = []

    def Thread(self, **kwargs):
        thread = FakeThread(self.calls, **kwargs)
        self.created.append(thread)
        return thread


@pytest.fixture
def harness(monkeypatch):
    calls = []
    delivery_calls = []
    session = FakeSession()
    registry = FakeRegistry(calls)
    sm = FakeStreamManager(calls)
    th = FakeThreading(calls)
    knobs = {"claim": "claim-1", "drop_error": None}

    def claim_event_delivery(event, consumer):
        calls.append("claim")
        return knobs["claim"]

    def complete_event_delivery(event, claim):
        calls.append("complete")
        delivery_calls.append(("complete", claim))

    def release_event_delivery(event, claim):
        calls.append("release")
        delivery_calls.append(("release", claim))

    def drop_completion_delivery(delegation_id, claim_id):
        calls.append("drop")
        delivery_calls.append(("drop", delegation_id, claim_id))
        if knobs["drop_error"] is not None:
            raise knobs["drop_error"]

    monkeypatch.setattr(process_registry_module, "process_registry", registry)
    monkeypatch.setattr(async_delegation, "claim_event_delivery", claim_event_delivery)
    monkeypatch.setattr(async_delegation, "complete_event_delivery", complete_event_delivery)
    monkeypatch.setattr(async_delegation, "release_event_delivery", release_event_delivery)
    monkeypatch.setattr(async_delegation, "drop_completion_delivery", drop_completion_delivery)
    monkeypatch.setattr(streaming, "stream_manager", sm)
    monkeypatch.setattr(streaming, "threading", SimpleNamespace(Thread=th.Thread))
    streaming.clear_session_stopped(SESSION_ID)
    streaming.clear_session_stopped(OTHER_SESSION_ID)
    yield SimpleNamespace(
        calls=calls, session=session, registry=registry, sm=sm, th=th,
        delivery_calls=delivery_calls, knobs=knobs, monkeypatch=monkeypatch,
    )
    streaming.clear_session_stopped(SESSION_ID)
    streaming.clear_session_stopped(OTHER_SESSION_ID)


def _event(delegation_id=DELEGATION_ID, origin_session=SESSION_ID):
    return {
        "type": "async_delegation",
        "delegation_id": delegation_id,
        "session_key": f"agent:main:webui:dm:{origin_session}",
        "origin_ui_session_id": origin_session,
        "session_id": "child-1",
    }


# -- Acceptance 1 / 2: a child event arriving after Stop is dropped --------

def test_stopped_session_drops_completion(harness):
    """A child result arriving after Stop is dropped: no delivery, no thread."""
    streaming.mark_session_stopped(SESSION_ID)
    harness.registry.completion_queue.put(_event())
    harness.calls.clear()

    _drain_process_notifications_for_session(harness.session, SESSION_ID)

    assert harness.calls.count("drop") == 1
    assert "begin_stream" not in harness.calls
    assert "thread_start" not in harness.calls
    assert "complete" not in harness.calls
    # Releasing the claim puts the durable row back to pending, so a restart
    # would replay it -- that path must never be taken here.
    assert "release" not in harness.calls
    assert harness.registry.completion_queue.qsize() == 0
    # No thread was started, so _run_agent_streaming never ran and the stop
    # marker must still be there.
    assert streaming.session_is_stopped(SESSION_ID) is True


def test_drop_passes_delegation_id_and_claim(harness):
    """The dropped row uses this event's own delegation_id and this claim."""
    streaming.mark_session_stopped(SESSION_ID)
    harness.registry.completion_queue.put(_event("deleg-bbbb"))
    harness.calls.clear()

    _drain_process_notifications_for_session(harness.session, SESSION_ID)

    assert harness.delivery_calls == [("drop", "deleg-bbbb", "claim-1")]


# -- Acceptance 3: a session that was not stopped is unaffected -------------

def test_session_not_stopped_delivers_normally(harness):
    """A session that was not stopped delivers normally: stream + thread + ack."""
    harness.registry.completion_queue.put(_event())
    harness.calls.clear()

    _drain_process_notifications_for_session(harness.session, SESSION_ID)

    assert harness.calls == [
        "get_stream_id", "drain", "claim", "begin_stream", "thread_start", "complete",
    ]
    assert harness.delivery_calls == [("complete", "claim-1")]
    assert len(harness.th.created) == 1


# -- Acceptance 4: Stop only affects its own session -----------------------

def test_stopped_session_does_not_affect_other_sessions(harness):
    """Stopping session A does not affect session C: C still gets its event."""
    streaming.mark_session_stopped(SESSION_ID)
    other = FakeSession(OTHER_SESSION_ID)
    harness.registry.completion_queue.put(
        _event("deleg-ccc", origin_session=OTHER_SESSION_ID)
    )
    harness.calls.clear()

    _drain_process_notifications_for_session(other, OTHER_SESSION_ID)

    assert "drop" not in harness.calls
    assert "begin_stream" in harness.calls
    assert "complete" in harness.calls


# -- Acceptance 11: a failing drop still does not deliver ------------------

def test_drop_failure_still_does_not_deliver(harness, caplog):
    """A failing drop still does not deliver (a replay after restart is ok)."""
    streaming.mark_session_stopped(SESSION_ID)
    harness.registry.completion_queue.put(_event())
    harness.knobs["drop_error"] = RuntimeError("database is locked")
    harness.calls.clear()

    with caplog.at_level("WARNING"):
        _drain_process_notifications_for_session(harness.session, SESSION_ID)

    assert "begin_stream" not in harness.calls
    assert "thread_start" not in harness.calls
    assert "complete" not in harness.calls
    assert harness.registry.completion_queue.qsize() == 0
    assert any(
        r.levelname == "WARNING" and DELEGATION_ID in r.getMessage()
        for r in caplog.records
    )


# -- Review focus 1 / 3: every event is dropped, the marker has no TTL ------

def test_two_stopped_events_are_both_dropped_over_two_ticks(harness):
    """Two queued events: each one hits the gate, the queue ends up empty."""
    streaming.mark_session_stopped(SESSION_ID)
    harness.registry.completion_queue.put(_event("deleg-1"))
    harness.registry.completion_queue.put(_event("deleg-2"))
    harness.calls.clear()

    _drain_process_notifications_for_session(harness.session, SESSION_ID)

    assert harness.calls.count("drop") == 1
    assert harness.registry.completion_queue.qsize() == 1

    harness.calls.clear()
    _drain_process_notifications_for_session(harness.session, SESSION_ID)

    assert harness.calls.count("drop") == 1
    assert harness.registry.completion_queue.qsize() == 0
    assert harness.delivery_calls == [
        ("drop", "deleg-1", "claim-1"), ("drop", "deleg-2", "claim-1"),
    ]


def test_stop_marker_survives_until_the_next_turn(harness):
    """The marker has no TTL: an event that finished long ago is dropped too."""
    streaming.mark_session_stopped(SESSION_ID)
    event = _event()
    event["completed_at"] = time.time() - 3600
    harness.registry.completion_queue.put(event)
    harness.calls.clear()

    _drain_process_notifications_for_session(harness.session, SESSION_ID)

    assert "drop" in harness.calls
    assert "begin_stream" not in harness.calls


# -- Registry contract: an empty session id is a no-op ----------------------

def test_empty_session_id_is_a_no_op(harness):
    """An empty/None session id never records, reports or clears a marker."""
    streaming.mark_session_stopped("")
    streaming.mark_session_stopped(None)

    assert streaming.session_is_stopped("") is False
    assert streaming.session_is_stopped(None) is False
    assert "" not in streaming._STOPPED_SESSIONS
    assert None not in streaming._STOPPED_SESSIONS

    # Clearing an unknown/empty id must not raise.
    streaming.clear_session_stopped("")
    streaming.clear_session_stopped(None)

    assert streaming.session_is_stopped(SESSION_ID) is False
