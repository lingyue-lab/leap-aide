"""Unit tests for dropping the completions of a session the user stopped (#121).

The user pressed "Stop everything now" (POST /api/sessions/<id>/stop-all)
on session A while a delegated child was still running.  The child
finishes afterwards and its completion must NOT be delivered to A any
more -- A would light up again and start a new turn.  The turn-only Stop
button (/api/chat/cancel) does none of this: children keep running and
their results are still delivered.

No server fixture: the registry, the queue, the delegation claim helpers,
the stream manager and threading are all faked so a single drain tick can
be driven synchronously and its call order asserted.
"""
import io
import json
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


# -- Acceptance 1 / 2: a child event arriving after stop-all is dropped ----

def test_stopped_session_drops_completion(harness):
    """A child result arriving after stop-all is dropped: no delivery, no thread."""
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


# -- Acceptance 4: the stop marker only affects its own session ------------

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


# ── Stop-everything path: only stop-all interrupts children and marks ─────

class FakeClock:
    """Fake clock whose sleep() jumps the deadline forward.

    cancel_stream() waits up to 5 s for the agent to appear and up to 10 s
    for the agent thread to exit.  Both waits are wall-clock, so without
    this stub every cancel test would burn 15 s.
    """

    def __init__(self, start=1_000_000.0):
        self._now = start

    def time(self):
        return self._now

    def monotonic(self):
        return self._now

    def sleep(self, seconds):
        self._now += max(float(seconds), 0.05)


def _raise_key_error(_sid):
    raise KeyError(_sid)


@pytest.fixture
def cancel_env(monkeypatch):
    """A live stream owned by SESSION_ID with the SDK delegation API faked."""
    import threading

    from app.api.config import AGENT_INSTANCES, CANCEL_FLAGS, ReplayableStream
    from app.api.stream_manager import stream_manager

    interrupt_calls = []
    knobs = {"interrupt_count": 1, "interrupt_error": None}

    def interrupt_for_session(session_key="", origin_ui_session_id="",
                              parent_session_id="", reason=""):
        interrupt_calls.append((origin_ui_session_id, reason))
        if knobs["interrupt_error"] is not None:
            raise knobs["interrupt_error"]
        return knobs["interrupt_count"]

    monkeypatch.setattr(async_delegation, "interrupt_for_session", interrupt_for_session)
    monkeypatch.setattr(streaming, "time", FakeClock())
    # cancel_stream's session cleanup would otherwise hit state.db.
    monkeypatch.setattr(streaming, "get_session", _raise_key_error)

    stream_manager._streams.clear()
    stream_manager._session_streams.clear()
    CANCEL_FLAGS.clear()
    AGENT_INSTANCES.clear()
    streaming.clear_session_stopped(SESSION_ID)

    stream_id = "agent-stream"
    stream_manager._streams[stream_id] = ReplayableStream()
    stream_manager._session_streams[SESSION_ID] = stream_id
    CANCEL_FLAGS[stream_id] = threading.Event()

    yield SimpleNamespace(
        stream_id=stream_id, interrupt_calls=interrupt_calls, knobs=knobs,
        stream_manager=stream_manager,
    )

    stream_manager._streams.clear()
    stream_manager._session_streams.clear()
    CANCEL_FLAGS.clear()
    AGENT_INSTANCES.clear()
    streaming.clear_session_stopped(SESSION_ID)


# ── Acceptance case 6: stop-everything interrupts this session's children ─

def test_stop_everything_interrupts_the_session_children(cancel_env):
    """stop_session_everything interrupts the children and marks the session."""
    outcome = streaming.stop_session_everything(SESSION_ID)

    assert outcome == {"main": True, "children": 1}
    assert cancel_env.interrupt_calls == [(SESSION_ID, "session cancelled")]
    assert streaming.session_is_stopped(SESSION_ID) is True


# ── Acceptance case 7: interrupt mode neither interrupts nor discards ─────

def test_default_cancel_keeps_child_deliveries(cancel_env):
    """The defaults (busy_input_mode=interrupt, used on shutdown) do not interrupt or mark."""
    assert streaming.cancel_stream(cancel_env.stream_id) is True

    assert cancel_env.interrupt_calls == []
    assert streaming.session_is_stopped(SESSION_ID) is False


# ── Acceptance case 8: an interrupt that raises does not block stop-all ───

def test_interrupt_failure_does_not_block_stop_everything(cancel_env):
    """A failed child interrupt does not block stop-everything: the marker
    is still written first and the main turn is still torn down."""
    cancel_env.knobs["interrupt_error"] = RuntimeError("registry unavailable")

    outcome = streaming.stop_session_everything(SESSION_ID)

    assert outcome == {"main": True, "children": 0}
    assert cancel_env.interrupt_calls == [(SESSION_ID, "session cancelled")]
    assert streaming.session_is_stopped(SESSION_ID) is True


# ── Acceptance case 9: idempotence (an unknown stream) ────────────────────

def test_cancel_of_unknown_stream_marks_nothing(cancel_env):
    """Cancelling an unknown stream: no marker, no child interrupt, returns False.

    This stream-scoped dead end is why stop_session_everything takes a
    session id: main may already have ended while children keep running.
    """
    assert streaming.cancel_stream("no-such-stream", discard_completions=True) is False

    assert cancel_env.interrupt_calls == []
    assert streaming.session_is_stopped(SESSION_ID) is False


# ── Acceptance case 10: stop-everything with no live children ─────────────

def test_stop_everything_without_live_children_still_marks(cancel_env):
    """interrupt_for_session returns 0 (no live child): the stop still succeeds and marks."""
    cancel_env.knobs["interrupt_count"] = 0

    outcome = streaming.stop_session_everything(SESSION_ID)

    assert outcome == {"main": True, "children": 0}
    assert streaming.session_is_stopped(SESSION_ID) is True


# ── Acceptance case 13: the marker is written before the agent registers ──

def test_stop_everything_marks_before_the_agent_registers(cancel_env):
    """The marker is written first, even before the agent registers."""
    from app.api.config import AGENT_INSTANCES

    assert cancel_env.stream_id not in AGENT_INSTANCES

    outcome = streaming.stop_session_everything(SESSION_ID)

    assert outcome["main"] is True
    assert streaming.session_is_stopped(SESSION_ID) is True
    assert cancel_env.interrupt_calls == [(SESSION_ID, "session cancelled")]


# ── Review Focus 5: the default must not discard ──────────────────────────

def test_cancel_stream_default_keeps_deliveries(cancel_env):
    """The signature pins it: discard_completions is keyword-only, default False."""
    import inspect

    param = inspect.signature(streaming.cancel_stream).parameters["discard_completions"]

    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is False


# ── Production wiring: each route must carry the right stop scope ─────────

def test_stop_all_route_stops_the_session_children(cancel_env):
    """POST /api/sessions/<id>/stop-all really marks and interrupts children.

    The cases above call stop_session_everything() directly, so they cannot
    catch a wiring regression in the route -- that would silently break the
    fix in production (issue #121).  This case drives the real route.
    """
    from app.api import routes

    handler = _FakeHandler()
    routes.handle_post(handler, _Parsed(f"/api/sessions/{SESSION_ID}/stop-all"))

    assert handler.status == 200
    payload = handler.payload()
    assert payload == {"ok": True, "main": True, "children": 1}
    assert streaming.session_is_stopped(SESSION_ID) is True
    assert cancel_env.interrupt_calls == [(SESSION_ID, "session cancelled")]


def test_chat_cancel_route_keeps_children_running(cancel_env):
    """Stop (/api/chat/cancel) interrupts only the turn.

    The reverse of the case above: the turn-only Stop must leave no stop
    marker (child results keep being delivered) and interrupt no child
    (children keep running).  This case drives the real route for the same
    reason -- a re-binding of the route to the stop-everything scope would
    silently break issue #121's split in production.
    """
    from app.api import routes

    handler = _FakeHandler()
    routes.handle_get(
        handler,
        _Parsed("/api/chat/cancel", f"stream_id={cancel_env.stream_id}"),
    )

    assert handler.status == 200
    payload = handler.payload()
    assert payload == {
        "ok": True, "cancelled": True, "stream_id": cancel_env.stream_id,
    }
    assert streaming.session_is_stopped(SESSION_ID) is False
    assert cancel_env.interrupt_calls == []


# -- A new turn revives the session; deleting it cleans the marker up ------

@pytest.fixture
def turn_env(monkeypatch):
    """Fake environment for the REAL _run_agent_streaming turn entry point.

    The drain `harness` fixture replaces `streaming.threading` with a
    Thread-only namespace, but _run_agent_streaming also needs
    threading.Event -- so this fixture keeps its own stub (with the real
    Event class) instead of reusing the drain fixture.
    """
    import threading as real_threading

    calls = []
    session = FakeSession()
    registry = FakeRegistry(calls)
    sm = FakeStreamManager(calls)
    th = FakeThreading(calls)

    def claim_event_delivery(event, consumer):
        calls.append("claim")
        return "claim-1"

    def complete_event_delivery(event, claim):
        calls.append("complete")

    def release_event_delivery(event, claim):
        calls.append("release")

    def drop_completion_delivery(delegation_id, claim_id):
        calls.append("drop")

    monkeypatch.setattr(process_registry_module, "process_registry", registry)
    monkeypatch.setattr(async_delegation, "claim_event_delivery", claim_event_delivery)
    monkeypatch.setattr(async_delegation, "complete_event_delivery", complete_event_delivery)
    monkeypatch.setattr(async_delegation, "release_event_delivery", release_event_delivery)
    monkeypatch.setattr(async_delegation, "drop_completion_delivery", drop_completion_delivery)
    monkeypatch.setattr(streaming, "stream_manager", sm)
    monkeypatch.setattr(
        streaming, "threading",
        SimpleNamespace(Thread=th.Thread, Event=real_threading.Event),
    )
    streaming.clear_session_stopped(SESSION_ID)
    yield SimpleNamespace(
        calls=calls, session=session, registry=registry, sm=sm, th=th,
    )
    streaming.clear_session_stopped(SESSION_ID)


def test_new_turn_clears_the_stop_marker(turn_env):
    """A new turn revives the session: the stop marker is cleared.

    The turn entry point returns immediately when the stream does not
    exist, but the marker must already have been cleared there.
    """
    streaming.mark_session_stopped(SESSION_ID)
    assert streaming.session_is_stopped(SESSION_ID) is True

    streaming._run_agent_streaming(
        SESSION_ID, "hello", "@test:model", "/tmp/ws", "no-such-stream",
    )

    assert streaming.session_is_stopped(SESSION_ID) is False

    # A later child result is delivered normally again.
    turn_env.registry.completion_queue.put(_event())
    turn_env.calls.clear()
    _drain_process_notifications_for_session(turn_env.session, SESSION_ID)

    assert "drop" not in turn_env.calls
    assert "begin_stream" in turn_env.calls


class _FakeHandler:
    """Minimal stand-in for the BaseHTTPRequestHandler routes expect."""

    def __init__(self, body=None):
        self.status = None
        raw = json.dumps(body).encode("utf-8") if body is not None else b"{}"
        self.headers = {"Content-Length": str(len(raw))}
        self.rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()

    def send_response(self, status):
        self.status = status

    def send_header(self, *args):
        pass

    def end_headers(self):
        pass

    def payload(self):
        return json.loads(self.wfile.getvalue().decode("utf-8"))


class _Parsed:
    """Minimal stand-in for the parsed request object routes expect."""

    def __init__(self, path, query=""):
        self.path = path
        self.query = query


def test_session_delete_clears_the_stop_marker(monkeypatch, tmp_path):
    """Deleting a session drops its stop marker (no orphan entry)."""
    from app.api import routes
    import app.api.models as models

    sid = "sessdeleted"
    streaming.mark_session_stopped(sid)
    assert streaming.session_is_stopped(sid) is True

    monkeypatch.setattr(routes, "SESSIONS", {})
    monkeypatch.setattr(routes, "SESSION_DIR", tmp_path)
    monkeypatch.setattr(routes, "SESSION_INDEX_FILE", tmp_path / "_index.json")
    monkeypatch.setattr(models, "_get_session_db", lambda: None)
    monkeypatch.setattr(models, "delete_cli_session", lambda _sid: None)

    try:
        handler = _FakeHandler({"session_id": sid})
        routes.handle_post(handler, _Parsed("/api/session/delete"))

        assert handler.status == 200
        assert handler.payload() == {"ok": True}
        assert streaming.session_is_stopped(sid) is False
    finally:
        # The registry is process-global: never leak the marker into the
        # next test, not even when the assertions above fail.
        streaming.clear_session_stopped(sid)
