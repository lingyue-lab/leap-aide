"""Unit tests for aborting one delegate child by subagent id (issue #121).

The WebUI relays every delegate child event with both the child's session
id and the SDK's subagent id, so the backend can keep them paired and hand
the subagent id to the SDK's single-child interrupt primitive.

No server fixture: the registry is a plain module-level dict and the SDK
call is monkeypatched, so every case runs synchronously.
"""
import ast
import inspect
import io
import json
from types import SimpleNamespace

import pytest

from app.api import streaming

CHILD_ID = "child-sess-1"
OTHER_CHILD_ID = "child-sess-2"
SUBAGENT_ID = "sa-0-abcdef12"
OTHER_SUBAGENT_ID = "sa-1-99887766"


@pytest.fixture(autouse=True)
def clean_registry():
    streaming.forget_child_subagent(CHILD_ID)
    streaming.forget_child_subagent(OTHER_CHILD_ID)
    yield
    streaming.forget_child_subagent(CHILD_ID)
    streaming.forget_child_subagent(OTHER_CHILD_ID)


# ── mapping writes ─────────────────────────────────────────────────────────

def test_record_stores_the_pairing():
    """A recorded child -> subagent pairing reads back unchanged."""
    streaming.record_child_subagent(CHILD_ID, SUBAGENT_ID)

    assert streaming.lookup_child_subagent(CHILD_ID) == SUBAGENT_ID


def test_record_overwrites_a_reused_child_session_id():
    """A repeated child_session_id overwrites the previous value."""
    streaming.record_child_subagent(CHILD_ID, SUBAGENT_ID)
    streaming.record_child_subagent(CHILD_ID, OTHER_SUBAGENT_ID)

    assert streaming.lookup_child_subagent(CHILD_ID) == OTHER_SUBAGENT_ID


def test_record_ignores_a_missing_child_session_id():
    '''No mapping is written when child_session_id is missing or 'unknown'.'''
    streaming.record_child_subagent("", SUBAGENT_ID)
    streaming.record_child_subagent(None, SUBAGENT_ID)
    streaming.record_child_subagent("unknown", SUBAGENT_ID)

    assert streaming.lookup_child_subagent("") is None
    assert streaming.lookup_child_subagent(None) is None
    assert streaming.lookup_child_subagent("unknown") is None


def test_record_ignores_a_missing_subagent_id():
    """No mapping is written when subagent_id is None or an empty string."""
    streaming.record_child_subagent(CHILD_ID, None)
    streaming.record_child_subagent(CHILD_ID, "")

    assert streaming.lookup_child_subagent(CHILD_ID) is None


def test_lookup_of_an_unknown_child_returns_none():
    """Looking up an unknown child returns None instead of raising."""
    assert streaming.lookup_child_subagent("never-seen") is None


# ── the spawn_requested anchor the SDK never forwards ──────────────────────

def test_spawn_requested_event_is_never_relayed():
    """`subagent.spawn_requested` must not appear as a literal in streaming.

    The SDK's relay callback drops that event type before it reaches the
    WebUI (it is neither a legacy-mapped event nor a DelegateEvent
    member), so any branch on it in this module would be dead code. The
    spec's original mapping anchor was spawn_requested; this guards it
    from creeping back in -- the anchor is subagent.start.
    """
    tree = ast.parse(inspect.getsource(streaming))
    literals = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }

    assert "subagent.spawn_requested" not in literals


# ── degrade when the SDK is unavailable ─────────────────────────────────────

def test_abort_returns_false_when_the_sdk_is_unavailable(monkeypatch):
    """A missing SDK module degrades quietly: False, no exception."""

    def _boom():
        raise ImportError("No module named 'requests'")

    monkeypatch.setattr(streaming, "_import_interrupt_subagent", _boom)

    streaming.record_child_subagent(CHILD_ID, SUBAGENT_ID)

    assert streaming.abort_subagent_session(CHILD_ID) is False


# ── endpoint contract ──────────────────────────────────────────────────────

class _FakeHandler:
    """Minimal stand-in for the BaseHTTPRequestHandler routes expect."""

    def __init__(self, body=None):
        self.status = None
        raw = b"" if body is None else b"{}"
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
    """Minimal stand-in for the parsed request object handle_post expects."""

    def __init__(self, path):
        self.path = path
        self.query = ""


@pytest.fixture
def abort_env(monkeypatch):
    """A recorded child -> subagent pairing plus a fake SDK interrupt."""
    from app.api import routes

    calls = []

    def fake_interrupt(subagent_id):
        calls.append(subagent_id)
        return True

    monkeypatch.setattr(streaming, "_import_interrupt_subagent", lambda: fake_interrupt)
    monkeypatch.setattr(routes, "_check_csrf", lambda handler: True)

    streaming.record_child_subagent(CHILD_ID, SUBAGENT_ID)
    yield SimpleNamespace(calls=calls)
    streaming.forget_child_subagent(CHILD_ID)


def test_endpoint_aborts_the_mapped_child(abort_env):
    """The endpoint hands the mapped subagent_id to the SDK interrupt primitive."""
    from app.api import routes

    handler = _FakeHandler()
    routes.handle_post(handler, _Parsed(f"/api/sessions/{CHILD_ID}/abort"))

    assert handler.status == 200
    assert handler.payload() == {
        "ok": True,
        "aborted": True,
        "child_session_id": CHILD_ID,
    }
    assert abort_env.calls == [SUBAGENT_ID]


def test_endpoint_reports_failure_without_a_404(abort_env):
    """A missing mapping still returns 200 + aborted:false, not an error."""
    from app.api import routes

    handler = _FakeHandler()
    routes.handle_post(handler, _Parsed("/api/sessions/never-seen/abort"))

    assert handler.status == 200
    assert handler.payload() == {
        "ok": True,
        "aborted": False,
        "child_session_id": "never-seen",
    }
    assert abort_env.calls == []


def test_endpoint_reports_a_failing_interrupt_without_a_404(abort_env, monkeypatch):
    """An SDK False result is also 200 + aborted:false."""
    from app.api import routes

    monkeypatch.setattr(streaming, "_import_interrupt_subagent", lambda: (lambda sid: False))

    handler = _FakeHandler()
    routes.handle_post(handler, _Parsed(f"/api/sessions/{CHILD_ID}/abort"))

    assert handler.status == 200
    assert handler.payload()["aborted"] is False


def test_endpoint_does_not_shadow_the_children_endpoint(abort_env):
    """The new branch must not shadow /api/sessions/<id>/children."""
    from app.api import routes

    handler = _FakeHandler()
    handled = routes.handle_post(handler, _Parsed(f"/api/sessions/{CHILD_ID}/children"))

    # /children is a GET route: handle_post must not claim it.
    assert handled is not True or handler.status != 200


# ── aborting one child must not touch the parent or its siblings ───────────

def test_abort_touches_neither_the_parent_session_nor_other_children(abort_env, monkeypatch):
    """Aborting one child writes no stop marker and touches no sibling mapping."""
    from app.api import routes

    parent_session = "parent-sess-1"
    streaming.record_child_subagent(OTHER_CHILD_ID, OTHER_SUBAGENT_ID)
    streaming.mark_session_stopped(parent_session)
    try:
        handler = _FakeHandler()
        routes.handle_post(handler, _Parsed(f"/api/sessions/{CHILD_ID}/abort"))

        assert handler.payload()["aborted"] is True
        # The parent's stop marker (PR #129 semantics) is untouched.
        assert streaming.session_is_stopped(parent_session) is True
        # The sibling child's pairing is untouched.
        assert streaming.lookup_child_subagent(OTHER_CHILD_ID) == OTHER_SUBAGENT_ID
    finally:
        streaming.clear_session_stopped(parent_session)
        streaming.forget_child_subagent(OTHER_CHILD_ID)


def test_abort_does_not_drop_the_child_result(abort_env, monkeypatch):
    """Aborting writes no drop marker: the child partial result is still delivered."""
    from app.api import routes

    parent_session = "parent-sess-1"
    handler = _FakeHandler()
    routes.handle_post(handler, _Parsed(f"/api/sessions/{CHILD_ID}/abort"))

    assert handler.payload()["aborted"] is True
    # No session was marked stopped -> the child's completion is still
    # delivered to the parent (the "result delivered as usual" decision).
    assert streaming.session_is_stopped(parent_session) is False
    assert streaming.session_is_stopped(CHILD_ID) is False
