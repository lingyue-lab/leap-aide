"""Stop scopes (issue #121): turn-only Stop vs session-wide stop-all.

Stop (/api/chat/cancel) must interrupt ONLY the main turn: the session is
not marked stopped and its children keep running, so their results are
still delivered.  POST /api/sessions/<id>/stop-all is the explicit
session-scoped operation: mark the session stopped, interrupt the main
turn if it is running, and interrupt every child.

No server fixture: the stream manager, the SDK delegation API and the
clock are faked so every call runs synchronously.
"""
import io
import json
from types import SimpleNamespace

import pytest

# app.api first: importing app.api.config appends the hermes-agent dir to
# sys.path, which is what makes the `tools.*` imports below resolve.
from app.api import streaming

import tools.async_delegation as async_delegation

SESSION_ID = "sess-stop-scope"


class FakeClock:
    """Fake clock whose sleep() jumps the deadline forward.

    cancel_stream() waits up to 5 s for the agent to appear; that wait is
    wall-clock, so without this stub every test would burn seconds.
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


class _Handler:
    """Minimal stand-in for the BaseHTTPRequestHandler routes expect."""

    def __init__(self, body=None):
        raw = json.dumps(body).encode("utf-8") if body is not None else b"{}"
        self.status = None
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


@pytest.fixture
def stop_env(monkeypatch):
    """Faked environment: controllable main stream + recorded child interrupts."""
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

    def start_main():
        """Register a live main stream owned by SESSION_ID (main running)."""
        stream_id = "scope-stream"
        stream_manager._streams[stream_id] = ReplayableStream()
        stream_manager._session_streams[SESSION_ID] = stream_id
        CANCEL_FLAGS[stream_id] = threading.Event()
        return stream_id

    yield SimpleNamespace(
        interrupt_calls=interrupt_calls, knobs=knobs, start_main=start_main,
        stream_manager=stream_manager,
    )

    stream_manager._streams.clear()
    stream_manager._session_streams.clear()
    CANCEL_FLAGS.clear()
    AGENT_INSTANCES.clear()
    streaming.clear_session_stopped(SESSION_ID)


# ── stop_session_everything: the session-scoped entry point ────────────────

def test_stop_everything_with_main_running(stop_env):
    """Main running: main torn down, children interrupted, marker written."""
    stop_env.start_main()

    outcome = streaming.stop_session_everything(SESSION_ID)

    assert outcome == {"main": True, "children": 1}
    assert streaming.session_is_stopped(SESSION_ID) is True
    assert stop_env.interrupt_calls == [(SESSION_ID, "session cancelled")]


def test_stop_everything_after_main_ended(stop_env):
    """Core regression: main already ended -> main False, but the marker is
    written and the children are interrupted anyway.

    cancel_stream() bails out at Step 1 when the stream is gone, so a
    stream-scoped entry point would do nothing at all here — this is the
    exact state "stop everything" exists for.
    """
    assert stop_env.stream_manager.get_stream_id(SESSION_ID) is None

    outcome = streaming.stop_session_everything(SESSION_ID)

    assert outcome == {"main": False, "children": 1}
    assert streaming.session_is_stopped(SESSION_ID) is True
    assert stop_env.interrupt_calls == [(SESSION_ID, "session cancelled")]


def test_stop_everything_empty_session_id_is_a_no_op():
    """An empty session id returns the empty result and raises nothing."""
    assert streaming.stop_session_everything("") == {"main": False, "children": 0}


# ── POST /api/sessions/<id>/stop-all ──────────────────────────────────────

def test_stop_all_endpoint(stop_env):
    """200 + {ok, main, children} and the stop side effects really happened."""
    from app.api import routes

    stop_env.start_main()
    handler = _Handler()
    routes.handle_post(handler, _Parsed(f"/api/sessions/{SESSION_ID}/stop-all"))

    assert handler.status == 200
    payload = handler.payload()
    assert payload["ok"] is True
    assert payload["main"] is True
    assert payload["children"] == 1
    assert "aborted" not in payload  # stop-all, not the /abort branch
    assert streaming.session_is_stopped(SESSION_ID) is True
    assert stop_env.interrupt_calls == [(SESSION_ID, "session cancelled")]


def test_stop_all_endpoint_when_main_already_ended(stop_env):
    """main: False is a normal result — 200 + ok, never an error."""
    from app.api import routes

    handler = _Handler()
    routes.handle_post(handler, _Parsed(f"/api/sessions/{SESSION_ID}/stop-all"))

    assert handler.status == 200
    payload = handler.payload()
    assert payload["ok"] is True
    assert payload["main"] is False
    assert isinstance(payload["children"], int)
    assert streaming.session_is_stopped(SESSION_ID) is True
    assert stop_env.interrupt_calls == [(SESSION_ID, "session cancelled")]


def test_stop_all_endpoint_requires_session_id(stop_env):
    """No session id anywhere -> 400 + {ok: False}, nothing interrupted."""
    from app.api import routes

    handler = _Handler()
    routes.handle_post(handler, _Parsed("/api/sessions//stop-all"))

    assert handler.status == 400
    payload = handler.payload()
    assert payload["ok"] is False
    assert "error" in payload
    assert stop_env.interrupt_calls == []


def test_stop_all_endpoint_body_session_id_takes_priority(stop_env):
    """A session_id in the body wins over the path segment."""
    from app.api import routes

    handler = _Handler({"session_id": SESSION_ID})
    routes.handle_post(handler, _Parsed("/api/sessions/path-only-session/stop-all"))

    assert handler.status == 200
    payload = handler.payload()
    assert payload["ok"] is True
    # The body's session was stopped; the path's session was not touched.
    assert streaming.session_is_stopped(SESSION_ID) is True
    assert streaming.session_is_stopped("path-only-session") is False
    assert stop_env.interrupt_calls == [(SESSION_ID, "session cancelled")]


def test_stop_all_endpoint_reports_internal_errors(stop_env, monkeypatch, caplog):
    """A raising stop_session_everything -> 500 + {ok: False, error}, logged."""
    from app.api import routes

    def _boom(_session_id):
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(routes, "stop_session_everything", _boom)
    handler = _Handler()
    with caplog.at_level("WARNING"):
        routes.handle_post(handler, _Parsed(f"/api/sessions/{SESSION_ID}/stop-all"))

    assert handler.status == 500
    payload = handler.payload()
    assert payload["ok"] is False
    assert "error" in payload
    assert any("[stop-all]" in r.getMessage() for r in caplog.records)


# ── /api/chat/cancel: turn-only scope ─────────────────────────────────────

def test_chat_cancel_keeps_children_and_delivery(stop_env):
    """Stop only interrupts the main turn: no stop marker (child results
    keep being delivered) and no child interrupts (children keep running)."""
    from app.api import routes

    stream_id = stop_env.start_main()
    handler = _Handler()
    routes.handle_get(handler, _Parsed("/api/chat/cancel", f"stream_id={stream_id}"))

    assert handler.status == 200
    payload = handler.payload()
    assert payload["ok"] is True
    assert payload["cancelled"] is True
    assert streaming.session_is_stopped(SESSION_ID) is False
    assert stop_env.interrupt_calls == []


# ── Segment literals must not shadow each other ────────────────────────────

def test_abort_route_does_not_hit_stop_all(stop_env):
    """/abort keeps its own branch: no stop marker, no session-wide interrupt."""
    from app.api import routes

    handler = _Handler()
    routes.handle_post(handler, _Parsed(f"/api/sessions/{SESSION_ID}/abort"))

    assert handler.status == 200
    payload = handler.payload()
    assert "aborted" in payload
    assert "main" not in payload
    assert streaming.session_is_stopped(SESSION_ID) is False
    assert stop_env.interrupt_calls == []


def test_children_routes_do_not_hit_stop_all(stop_env):
    """/children and /children/status are GET-only; through handle_post they
    match no branch, and through handle_get /stop-all matches none — so none
    of them can trigger stop-all's side effects."""
    from app.api import routes

    for path in (
        f"/api/sessions/{SESSION_ID}/children",
        f"/api/sessions/{SESSION_ID}/children/status",
    ):
        handler = _Handler()
        handled = routes.handle_post(handler, _Parsed(path))

        assert handled is False  # 404: no POST branch claimed the path
        assert handler.status is None
        assert streaming.session_is_stopped(SESSION_ID) is False
        assert stop_env.interrupt_calls == []

    handler = _Handler()
    handled = routes.handle_get(handler, _Parsed(f"/api/sessions/{SESSION_ID}/stop-all"))

    assert handled is False  # GET /stop-all is not a GET route
    assert handler.status is None
    assert streaming.session_is_stopped(SESSION_ID) is False
    assert stop_env.interrupt_calls == []
