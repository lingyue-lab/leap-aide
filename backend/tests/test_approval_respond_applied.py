"""applied-flag tests for approval respond (issue #92, scenario 4)."""
import io
import json
import pathlib

REPO_ROOT = pathlib.Path(__file__).parent.parent.resolve()
import sys
sys.path.insert(0, str(REPO_ROOT))

import pytest

# Import approval internals — shared module-level state within this process.
# The SDK is optional: without it the file must SKIP, not fail collection.
try:
    import tools.approval
    APPROVAL_AVAILABLE = True
except ImportError:
    APPROVAL_AVAILABLE = False

pytestmark = pytest.mark.skipif(
    not APPROVAL_AVAILABLE,
    reason="tools.approval not available in this environment"
)

from app.api import routes
from app.api.config import ReplayableStream
from app.api.session_keys import sdk_session_key


class _FakeHandler:
    def __init__(self):
        self.status = None
        self.headers = None  # _accepts_gzip sees no Accept-Encoding
        self.wfile = io.BytesIO()

    def send_response(self, status):
        self.status = status

    def send_header(self, *args):
        pass

    def end_headers(self):
        pass

    def payload(self):
        return json.loads(self.wfile.getvalue().decode("utf-8"))


@pytest.fixture
def clean_pending():
    with tools.approval._lock:
        saved = dict(tools.approval._pending)
        tools.approval._pending.clear()
    yield
    with tools.approval._lock:
        tools.approval._pending.clear()
        tools.approval._pending.update(saved)


def test_applied_false_when_nothing_to_resolve(clean_pending, monkeypatch):
    monkeypatch.setattr(routes, "resolve_gateway_approval", lambda *a, **k: 0)
    h = _FakeHandler()
    routes._handle_approval_respond(
        h, {"session_id": "s1", "choice": "deny", "approval_id": "a1"})
    assert h.status == 200
    assert h.payload() == {"ok": True, "applied": False, "choice": "deny"}


def test_applied_true_when_pending_present(clean_pending, monkeypatch):
    monkeypatch.setattr(routes, "resolve_gateway_approval", lambda *a, **k: 0)
    with tools.approval._lock:
        tools.approval._pending[sdk_session_key("s1")] = {"approval_id": "a1", "command": "ls"}
    h = _FakeHandler()
    routes._handle_approval_respond(
        h, {"session_id": "s1", "choice": "deny", "approval_id": "a1"})
    assert h.payload()["applied"] is True


def test_applied_true_when_gateway_entry_resolved(clean_pending, monkeypatch):
    monkeypatch.setattr(routes, "resolve_gateway_approval", lambda *a, **k: 1)
    h = _FakeHandler()
    routes._handle_approval_respond(
        h, {"session_id": "s1", "choice": "deny", "approval_id": "a1"})
    assert h.payload()["applied"] is True


def test_respond_with_approval_id_writes_marker(clean_pending, monkeypatch):
    """Behavioral, not a source grep: the handler really stamps the stream."""
    monkeypatch.setattr(routes, "resolve_gateway_approval", lambda *a, **k: 1)
    monkeypatch.setattr(routes, "get_session", lambda sid: object())
    stream = ReplayableStream()
    monkeypatch.setattr(routes.stream_manager, "get_stream_id", lambda sid: "st1")
    monkeypatch.setattr(routes.stream_manager, "get_stream_by_id", lambda sid: stream)
    with tools.approval._lock:
        tools.approval._pending[sdk_session_key("s1")] = {"approval_id": "a1", "command": "ls"}
    h = _FakeHandler()
    routes._handle_approval_respond(
        h, {"session_id": "s1", "choice": "deny", "approval_id": "a1"})
    assert ("approval_resolved", {"approval_id": "a1"}) in stream.replay()
