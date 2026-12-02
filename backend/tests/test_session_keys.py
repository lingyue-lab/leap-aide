"""Contract tests for the canonical SDK session key (issue #92 key fix).

The SDK addresses every per-session approval structure -- the gateway
queues, the notify callbacks, ``_pending``, the session allowlists and the
YOLO set -- by the key ``tools.approval.get_current_session_key()``
returns.  For the WebUI that key is the PREFIXED
``agent:main:webui:dm:<session_id>``, never the bare WebUI session id.

LeapAide used to register and look up approvals with the bare session id,
so ``_gateway_notify_cbs.get(...)`` never matched, the SDK returned
``pending_approval`` without emitting a stream event, and the approval
card never appeared in the UI.  These tests pin the shared key contract
and the exact probe that failed.
"""
import os
import pathlib
import sys
import threading
import types
import uuid

REPO_ROOT = pathlib.Path(__file__).parent.parent.resolve()
sys.path.insert(0, str(REPO_ROOT))

import pytest

try:
    import tools.approval
    APPROVAL_AVAILABLE = True
except ImportError:  # pragma: no cover - SDK absent in this environment
    APPROVAL_AVAILABLE = False

from app.api.session_keys import (  # noqa: E402
    PREFIX,
    note_session_key,
    sdk_session_key,
)


def _sid(tag="s"):
    return f"unit-key-{tag}-{uuid.uuid4().hex[:8]}"


# ── Key derivation ─────────────────────────────────────────────────────────

def test_prefix_is_the_canonical_webui_key_prefix():
    assert PREFIX == "agent:main:webui:dm:"


def test_falls_back_to_the_prefixed_key_when_nothing_was_recorded():
    sid = _sid("fallback")
    assert sdk_session_key(sid) == PREFIX + sid
    assert sdk_session_key(sid) == f"agent:main:webui:dm:{sid}"


def test_returns_the_recorded_key_after_note_session_key():
    sid = _sid("recorded")
    canonical = f"{PREFIX}{sid}:from-agent-thread"
    note_session_key(sid, canonical)
    assert sdk_session_key(sid) == canonical


def test_blank_session_id_passes_through():
    """An absent session id must not gain a prefix."""
    assert sdk_session_key("") == ""
    assert sdk_session_key("   ") == "   "


def test_already_prefixed_key_is_returned_unchanged():
    """``sdk_session_key`` is idempotent (fix round 1, finding 4).

    ``routes.submit_pending`` normalises whatever id it is handed, so a
    caller that already passes the SDK key must not get a second prefix:
    the entry would land in a queue no reader ever looks at.
    """
    sid = _sid("idem")
    key = PREFIX + sid
    assert sdk_session_key(key) == key
    # Deriving twice yields the same single-prefixed key.
    assert sdk_session_key(sdk_session_key(sid)) == key
    # A recorded key wins, and re-deriving from it is still a no-op.
    note_session_key(sid, key)
    assert sdk_session_key(key) == key


def test_note_session_key_ignores_blank_values():
    """A blank key must never shadow the prefix fallback."""
    sid = _sid("blankkey")
    note_session_key(sid, "")
    assert sdk_session_key(sid) == PREFIX + sid
    note_session_key("", f"{PREFIX}x")
    assert sdk_session_key("") == ""


def test_concurrent_notes_do_not_corrupt_the_mapping():
    """Recording from several threads keeps every session's own key."""
    count = 8
    sids = [_sid(f"conc{i}") for i in range(count)]
    barrier = threading.Barrier(count)
    errors = []

    def _work(sid):
        expected = PREFIX + sid
        try:
            barrier.wait(5)
            for _ in range(50):
                note_session_key(sid, expected)
                got = sdk_session_key(sid)
                if got != expected:
                    errors.append((sid, got))
        except Exception as exc:  # pragma: no cover - surfaced via errors
            errors.append(exc)

    threads = [threading.Thread(target=_work, args=(s,)) for s in sids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors, f"concurrent mapping corrupted: {errors[:3]}"
    for sid in sids:
        assert sdk_session_key(sid) == PREFIX + sid


# ── Both sides of the approval chain agree ─────────────────────────────────

def test_agent_turn_binds_and_unbinds_one_sdk_key():
    """Findings 1+2: the turn derives ONE key and reuses it end to end.

    Source-level guard: the thread bindings must take ``_sdk_key`` (not a
    second literal that merely happens to match), and the teardown must
    unregister with that same key instead of re-deriving it.
    """
    src = (REPO_ROOT / "app" / "api" / "streaming.py").read_text(
        encoding="utf-8")
    start = src.find("def _run_agent_streaming(")
    assert start != -1, "the agent turn function must exist"
    turn = src[start:]
    # No independent literal survives in the turn's binding sites.
    assert 'session_key=f"{PREFIX}' not in turn
    assert 'HERMES_SESSION_KEY=f"{PREFIX}' not in turn
    assert "gateway_session_key'] = f\"{PREFIX}" not in turn
    # Every site reads the one derived key, including the unregister.
    assert "session_key=_sdk_key," in turn
    assert "HERMES_SESSION_KEY=_sdk_key," in turn
    assert "_agent_kwargs['gateway_session_key'] = _sdk_key" in turn
    assert "_unreg_notify(_sdk_key" in turn


@pytest.fixture
def agent_thread_key():
    """Bind the session context exactly as streaming.py does per turn.

    ``set_session_vars(session_key=PREFIX + session_id, ...)`` is what the
    agent thread does before it registers the approval notify callback, so
    ``get_current_session_key()`` resolves the prefixed key from inside it.
    """
    from gateway import session_context as sc

    sid = _sid("agent")
    engaged_before = sc._session_context_engaged
    tokens = sc.set_session_vars(
        session_key=f"{PREFIX}{sid}",
        session_id=sid,
        ui_session_id=sid,
        source="webui",
        cwd=str(REPO_ROOT),
        cron_session="",
    )
    try:
        yield sid
    finally:
        for token in tokens:
            try:
                token.var.reset(token)
            except Exception:  # pragma: no cover - defensive
                pass
        # set_session_vars flips a process-level flag; leave the process as
        # we found it so later tests keep the os.environ fallback.
        sc._session_context_engaged = engaged_before


def _cleanup_sdk_session(key):
    if not APPROVAL_AVAILABLE:
        return
    with tools.approval._lock:
        tools.approval._gateway_notify_cbs.pop(key, None)
        tools.approval._gateway_queues.pop(key, None)
        tools.approval._pending.pop(key, None)


@pytest.mark.skipif(
    not APPROVAL_AVAILABLE,
    reason="tools.approval not available in this environment",
)
def test_agent_thread_key_is_the_key_the_sdk_resolves(agent_thread_key):
    """The probe that failed: register key vs. resolved session key."""
    sid = agent_thread_key

    # This is the value streaming.py hands to register_gateway_notify().
    key = sdk_session_key(sid)
    assert key == tools.approval.get_current_session_key()

    try:
        note_session_key(sid, key)
        tools.approval.register_gateway_notify(key, lambda data: None)
        found = tools.approval._gateway_notify_cbs.get(
            tools.approval.get_current_session_key())
        assert found is not None, (
            "approval notify callback is not reachable from the agent "
            f"thread key (registered {key!r})")
    finally:
        _cleanup_sdk_session(key)


@pytest.mark.skipif(
    not APPROVAL_AVAILABLE,
    reason="tools.approval not available in this environment",
)
def test_bare_session_id_would_not_be_reachable(agent_thread_key):
    """Guard rail: the bare id is NOT the key space the SDK uses."""
    sid = agent_thread_key
    key = PREFIX + sid
    try:
        tools.approval.register_gateway_notify(sid, lambda data: None)
        assert tools.approval._gateway_notify_cbs.get(
            tools.approval.get_current_session_key()) is None
    finally:
        _cleanup_sdk_session(sid)


@pytest.mark.skipif(
    not APPROVAL_AVAILABLE,
    reason="tools.approval not available in this environment",
)
def test_list_gateway_approvals_finds_the_entry_under_the_sdk_key(
        agent_thread_key):
    """An entry enqueued by the agent thread is listed for our key."""
    sid = agent_thread_key

    # The agent thread enqueues under the key it resolves itself.
    agent_key = tools.approval.get_current_session_key()
    entry = tools.approval._ApprovalEntry({
        "command": "rm -rf /tmp/x",
        "description": "recursive delete",
        "pattern_key": "recursive delete",
        "pattern_keys": ["recursive delete"],
    })
    with tools.approval._lock:
        tools.approval._gateway_queues.setdefault(agent_key, []).append(entry)
    try:
        request_id = entry.data.get("request_id")
        listed = tools.approval.list_gateway_approvals(sdk_session_key(sid))
        assert listed, "list_gateway_approvals did not find the live entry"
        assert any(
            e.get("request_id") == request_id for e in listed
        ), f"listed entries do not include the live approval: {listed}"
        # The bare id resolves nothing -- that mismatch was the bug.
        assert tools.approval.list_gateway_approvals(sid) == []
    finally:
        _cleanup_sdk_session(agent_key)


@pytest.mark.skipif(
    not APPROVAL_AVAILABLE,
    reason="tools.approval not available in this environment",
)
def test_resolve_gateway_approval_unblocks_through_the_sdk_key(
        agent_thread_key):
    """The respond path must reach the entry the agent thread is waiting on."""
    sid = agent_thread_key
    agent_key = tools.approval.get_current_session_key()
    entry = tools.approval._ApprovalEntry({"command": "pkill -9 x"})
    with tools.approval._lock:
        tools.approval._gateway_queues.setdefault(agent_key, []).append(entry)
    try:
        assert tools.approval.resolve_gateway_approval(sid, "once") == 0
        resolved = tools.approval.resolve_gateway_approval(
            sdk_session_key(sid), "session", resolve_all=False)
        assert resolved == 1
        assert entry.event.is_set()
        assert entry.result == "session"
    finally:
        _cleanup_sdk_session(agent_key)


class _FakeHandler:
    """Minimal stand-in for the BaseHTTPRequestHandler the routes expect."""

    def __init__(self):
        import io
        self.status = None
        self.headers = None
        self.wfile = io.BytesIO()

    def send_response(self, status):
        self.status = status

    def send_header(self, *args):
        pass

    def end_headers(self):
        pass

    def payload(self):
        import json
        return json.loads(self.wfile.getvalue().decode("utf-8"))


@pytest.mark.skipif(
    not APPROVAL_AVAILABLE,
    reason="tools.approval not available in this environment",
)
def test_submit_pending_and_respond_agree_on_one_key():
    """The writer and the reader of the pending queue share the SDK key.

    routes.submit_pending stores under sdk_session_key(); respond pops the
    same queue by approval_id.  If the two disagreed the click would find
    nothing and silently do nothing.
    """
    from app.api import routes

    sid = _sid("respond")
    key = sdk_session_key(sid)
    try:
        routes.submit_pending(sid, {
            "command": "rm -rf /tmp/x",
            "pattern_key": "recursive delete",
            "pattern_keys": ["recursive delete"],
        })
        with tools.approval._lock:
            assert key in tools.approval._pending, (
                "submit_pending did not store under the SDK session key")
            approval_id = tools.approval._pending[key][0]["approval_id"]

        handler = _FakeHandler()
        routes._handle_approval_respond(handler, {
            "session_id": sid,
            "choice": "deny",
            "approval_id": approval_id,
        })
        assert handler.status == 200
        assert handler.payload()["applied"] is True
        with tools.approval._lock:
            assert key not in tools.approval._pending
    finally:
        _cleanup_sdk_session(key)


# ── The legacy sync chat path binds the same prefixed key ──────────────────

class _FakeSyncSession:
    """Stand-in for the routes session object (no disk state involved)."""

    def __init__(self, session_id, workspace):
        self.session_id = session_id
        self.model = "@openrouter:deepseek/deepseek-v4-flash"
        self.model_invalid = False
        self.workspace = str(workspace)
        self.messages = []

    def compact(self):
        return {"session_id": self.session_id, "model": self.model}

    def sync_webui_metadata(self):
        pass


def test_sync_chat_start_binds_the_prefixed_session_key(monkeypatch, tmp_path):
    """``routes._handle_chat_sync`` must bind the SDK key, not the bare id.

    The fallback ``POST /api/chat`` path builds a real AIAgent and
    registers thread-local/process env overrides, so the SDK resolves
    ``get_current_session_key()`` from ``HERMES_SESSION_KEY`` there.  A
    bare id would file every approval of that turn under a key no reader
    looks at -- the same mismatch the streaming path already avoids.

    The same handler used to import ``_restore_reasoning_metadata`` from
    ``app.api.streaming``, where the symbol no longer exists, so every
    request raised ImportError before the agent ran.  The test therefore
    also pins the post-run hand-off: the agent's returned messages become
    ``s.messages`` and the shared post-processor runs over the new slice,
    exactly as the streaming path does.
    """
    from app.api import config as api_config
    from app.api import routes
    from app.compat.env_overrides import env_override_ctx

    sid = _sid("sync")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    seen = {}

    class _FakeAgent:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def run_conversation(self, **kwargs):
            overrides = env_override_ctx.get() or {}
            seen["thread_key"] = overrides.get("HERMES_SESSION_KEY")
            seen["env_key"] = os.environ.get("HERMES_SESSION_KEY")
            # Raw model output: the <function_calls> block must be stripped
            # by the shared post-processor, not by the handler itself.
            return {
                "final_response": "ok",
                "completed": True,
                "messages": [
                    {"role": "user", "content": "hello"},
                    {
                        "role": "assistant",
                        "content": "ok<function_calls>x</function_calls>",
                    },
                ],
            }

    fake_mod = types.ModuleType("run_agent")
    fake_mod.AIAgent = _FakeAgent

    session = _FakeSyncSession(sid, workspace)
    monkeypatch.setitem(sys.modules, "run_agent", fake_mod)
    monkeypatch.setattr(routes, "get_session", lambda session_id, **kw: session)
    monkeypatch.setattr(routes, "resolve_trusted_workspace", lambda p: workspace)
    monkeypatch.setattr(routes, "_resolve_cli_toolsets", lambda: [])
    monkeypatch.setattr(
        api_config, "resolve_model_provider",
        lambda model_id: ("stub-test-model", "custom",
                          "http://127.0.0.1:11434/v1"))
    monkeypatch.setattr(
        api_config, "resolve_runtime_for_provider",
        lambda provider, base_url: ({}, provider, base_url))
    monkeypatch.delenv("HERMES_SESSION_KEY", raising=False)

    handler = _FakeHandler()
    routes._handle_chat_sync(handler, {
        "session_id": sid,
        "message": "hello",
        "workspace": str(workspace),
    })

    assert handler.status == 200, handler.payload()
    expected = f"{PREFIX}{sid}"
    # Both the thread override and the process env carry the SDK key.
    assert seen["thread_key"] == expected
    assert seen["env_key"] == expected
    assert seen["thread_key"].startswith("agent:main:webui:dm:")
    assert seen["env_key"].startswith("agent:main:webui:dm:")
    # The browser/CDP helpers still extract the bare id from this shape.
    assert seen["thread_key"].rsplit(":", 1)[-1] == sid
    assert seen["env_key"].rsplit(":", 1)[-1] == sid
    # The process-env override is restored, never leaked to later work.
    assert "HERMES_SESSION_KEY" not in os.environ
    # The handler used to raise ImportError before the run: it imported a
    # reasoning-metadata helper that no longer exists in app.api.streaming.
    # It now mirrors the streaming path -- the agent's returned list
    # replaces the session messages, then the shared post-processor runs
    # over the new slice (here: stripping the <function_calls> block).
    assert [m["role"] for m in session.messages] == ["user", "assistant"]
    assert session.messages[-1]["content"] == "ok"

