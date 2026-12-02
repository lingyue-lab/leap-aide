"""Tests for the real approval-state bridge (issue #92 empty footer).

The installed agent SDK exports no ``get_session_approved`` /
``revoke_session_approval`` / ``restore_session_approvals`` helpers, so the
WebUI fallback in ``routes.py`` used to install no-op lambdas.  The footer's
"session approvals" list therefore stayed empty after a click on "approve for
session", and revoke always reported failure.

The real state lives in ``tools.approval._session_approved`` (dict keyed by
the SDK session key) and ``tools.approval._permanent_approved`` (set), both
guarded by ``tools.approval._lock``.  ``app.api.approval_state`` reads and
writes exactly those structures under exactly that lock.

These tests drive the HTTP handler in-process (the test server runs in a
separate process, so SDK in-memory state written here is not visible there).
"""
import io
import json
import pathlib
import sys
from urllib.parse import parse_qs, urlparse

REPO_ROOT = pathlib.Path(__file__).parent.parent.resolve()
sys.path.insert(0, str(REPO_ROOT))

import pytest

try:
    import tools.approval
    APPROVAL_AVAILABLE = True
except ImportError:  # pragma: no cover - SDK absent in this environment
    APPROVAL_AVAILABLE = False

pytestmark = pytest.mark.skipif(
    not APPROVAL_AVAILABLE,
    reason="tools.approval not available in this environment",
)

from app.api import approval_state, routes  # noqa: E402
from app.api.session_keys import PREFIX, sdk_session_key  # noqa: E402


class _FakeHandler:
    """Minimal stand-in for the BaseHTTPRequestHandler the routes expect."""

    def __init__(self):
        self.status = None
        self.wfile = io.BytesIO()
        self.headers = {}

    def send_response(self, status):
        self.status = status

    def send_header(self, *args):
        pass

    def end_headers(self):
        pass

    def payload(self):
        return json.loads(self.wfile.getvalue().decode("utf-8"))


@pytest.fixture
def clean_approval_state():
    """Snapshot and clear the SDK's live approval state around each test."""
    with tools.approval._lock:
        saved_session = {
            key: set(value)
            for key, value in tools.approval._session_approved.items()
        }
        saved_permanent = set(tools.approval._permanent_approved)
        tools.approval._session_approved.clear()
        tools.approval._permanent_approved.clear()
    yield
    with tools.approval._lock:
        tools.approval._session_approved.clear()
        tools.approval._session_approved.update(saved_session)
        tools.approval._permanent_approved.clear()
        tools.approval._permanent_approved.update(saved_permanent)


@pytest.fixture
def no_session_lookup(monkeypatch):
    """Keep the endpoint from touching session storage on disk."""
    def _raise(sid):
        raise KeyError(sid)
    monkeypatch.setattr(routes, "get_session", _raise)


def _get_session_approved(sid):
    """Call GET /api/approval/session-approved and return the JSON payload."""
    parsed = urlparse(f"/api/approval/session-approved?session_id={sid}")
    handler = _FakeHandler()
    routes._handle_approval_session_list(handler, parsed)
    assert handler.status == 200, handler.payload()
    return handler.payload()


# ── The user's exact symptom: the footer list must not be empty ────────────

def test_session_approval_round_trip_reaches_the_endpoint(
        clean_approval_state, no_session_lookup):
    """approve_session() writes state the endpoint can actually list."""
    sid = "sess-roundtrip"
    tools.approval.approve_session(sdk_session_key(sid), "cmd:git status")

    payload = _get_session_approved(sid)

    assert payload["session_approved"] == ["cmd:git status"]


def test_permanent_approval_reaches_the_endpoint(
        clean_approval_state, no_session_lookup):
    """approve_permanent() writes the set the endpoint reports."""
    tools.approval.approve_permanent("cmd:rm -rf build")

    payload = _get_session_approved("sess-permanent")

    assert payload["permanent_approved"] == ["cmd:rm -rf build"]


# ── Revoke ────────────────────────────────────────────────────────────────

def test_revoke_pattern_is_true_once_then_false(
        clean_approval_state, no_session_lookup):
    sid = "sess-revoke"
    key = sdk_session_key(sid)
    tools.approval.approve_session(key, "cmd:ls")

    assert approval_state.revoke_pattern(sid, "cmd:ls") is True
    assert approval_state.revoke_pattern(sid, "cmd:ls") is False
    assert "cmd:ls" not in _get_session_approved(sid)["session_approved"]


def test_revoke_endpoint_reports_and_persists_the_removal(
        clean_approval_state, no_session_lookup, monkeypatch):
    """POST /api/approval/revoke removes a pattern the endpoint listed."""
    sid = "sess-revoke-http"
    tools.approval.approve_session(sdk_session_key(sid), "cmd:pwd")
    monkeypatch.setattr(routes, "get_session", lambda s: _StubSession())

    handler = _FakeHandler()
    routes._handle_approval_revoke(
        handler, {"session_id": sid, "pattern_key": "cmd:pwd"})

    assert handler.status == 200
    assert handler.payload() == {"ok": True, "revoked": "cmd:pwd"}
    monkeypatch.setattr(routes, "get_session", lambda s: (_ for _ in ()).throw(KeyError(s)))
    assert _get_session_approved(sid)["session_approved"] == []


class _StubSession:
    """Session stand-in for the revoke handler's persistence side effect."""

    session_approved = []

    def sync_webui_metadata(self, touch_updated_at=False):
        pass


# ── Restart path ──────────────────────────────────────────────────────────

def test_restore_patterns_rehydrates_the_sdk_state(clean_approval_state):
    """Persisted approvals restored at load time satisfy is_approved()."""
    sid = "sess-restore"
    key = sdk_session_key(sid)

    approval_state.restore_patterns(sid, ["cmd:git diff", "cmd:git log"])

    assert tools.approval.is_approved(key, "cmd:git diff") is True
    assert tools.approval.is_approved(key, "cmd:git log") is True
    assert tools.approval.is_approved(key, "cmd:git push") is False
    assert sorted(_get_session_approved(sid)["session_approved"]) == [
        "cmd:git diff", "cmd:git log"]


def test_restore_patterns_is_idempotent(clean_approval_state):
    sid = "sess-restore-twice"
    approval_state.restore_patterns(sid, ["cmd:ls"])
    approval_state.restore_patterns(sid, ["cmd:ls"])

    assert _get_session_approved(sid)["session_approved"] == ["cmd:ls"]


def test_session_load_restores_the_persisted_allowlist(
        clean_approval_state, monkeypatch):
    """The restart path: loading a session rehydrates its saved approvals."""
    from app.api import models

    sid = "sess-load-restore"
    stub = type("Stub", (), {
        "session_approved": ["cmd:git status"],
        "session_id": sid,
    })()
    monkeypatch.setattr(models.Session, "load",
                        classmethod(lambda cls, s: stub))
    monkeypatch.setattr(models, "_compute_delegate_info", lambda s: None)
    monkeypatch.setattr(models, "_notify_session_event",
                        lambda *a, **k: None)
    try:
        models.get_session(sid)
    finally:
        models.SESSIONS.pop(sid, None)

    assert tools.approval.is_approved(
        sdk_session_key(sid), "cmd:git status") is True


# ── Key handling ──────────────────────────────────────────────────────────

def test_prefixed_key_behaves_like_the_bare_id(
        clean_approval_state, no_session_lookup):
    """sdk_session_key is idempotent; callers may pass either form."""
    sid = "sess-prefixed"
    prefixed = f"{PREFIX}{sid}"
    tools.approval.approve_session(prefixed, "cmd:whoami")

    assert _get_session_approved(sid)["session_approved"] == ["cmd:whoami"]
    assert _get_session_approved(prefixed)["session_approved"] == ["cmd:whoami"]
    assert approval_state.revoke_pattern(prefixed, "cmd:whoami") is True
    assert _get_session_approved(sid)["session_approved"] == []


def test_session_patterns_returns_a_copy(clean_approval_state):
    sid = "sess-copy"
    tools.approval.approve_session(sdk_session_key(sid), "cmd:ls")

    copy = approval_state.session_patterns(sid)
    copy.add("cmd:rm")

    assert "cmd:rm" not in approval_state.session_patterns(sid)


# ── Fallback guard ────────────────────────────────────────────────────────

def test_fallback_does_not_shadow_the_sdk_lock_or_permanent_set():
    """Block B's ImportError fallback must keep block A's SDK objects."""
    assert routes._lock is tools.approval._lock
    assert routes._permanent_approved is tools.approval._permanent_approved
    # Either the SDK exports the list/revoke/restore helpers, or the bridge
    # must supply them; a no-op stand-in must never come back.
    if not hasattr(tools.approval, "get_session_approved"):
        assert routes.get_session_approved is approval_state.session_patterns
        assert routes.revoke_session_approval is approval_state.revoke_pattern
        assert routes.restore_session_approvals is approval_state.restore_patterns
