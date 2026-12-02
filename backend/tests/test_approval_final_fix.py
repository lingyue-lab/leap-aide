"""Final-fix tests for issue #92 (review findings I-1, I-2, I-3).

I-1: the minted approval_id must reach the LIVE gateway entry (the SDK's
     ``tools.approval._gateway_queues``), not only the repo-owned
     ``_pending`` queue, so the gateway entry, the streamed event, the
     respond by-id pop, the marker and the replay filter all share ONE id.

I-2: a respond that carried an approval_id but popped a DIFFERENT
     (unrelated, possibly already-dead) entry must not report
     ``applied: true`` and must not run the allowlist side effects for
     that unrelated entry.

I-3: the YOLO switch resolves pending approvals with ``choice='once'``
     and REMOVES the gateway entries, so the give-up monitor would stamp
     ``reason: 'timeout'`` and the UI would claim the command was NOT
     allowed -- although YOLO auto-approved it.  The YOLO sites must stamp
     ``approval_resolved`` with a non-timeout reason instead.
"""
import io
import json
import pathlib
import threading
import time

REPO_ROOT = pathlib.Path(__file__).parent.parent.resolve()
import sys
sys.path.insert(0, str(REPO_ROOT))

import pytest

try:
    import tools.approval
    APPROVAL_AVAILABLE = True
except ImportError:  # pragma: no cover - SDK absent in this environment
    APPROVAL_AVAILABLE = False

pytestmark = pytest.mark.skipif(
    not APPROVAL_AVAILABLE,
    reason="tools.approval not available in this environment"
)

from app.api import routes  # noqa: E402
from app.api import streaming  # noqa: E402
from app.api.config import ReplayableStream  # noqa: E402
from app.api.session_keys import sdk_session_key  # noqa: E402


class _FakeHandler:
    """Minimal stand-in for the BaseHTTPRequestHandler routes expect.

    *body* is JSON-encoded into ``rfile`` and announced via the
    ``Content-Length`` header, because ``handle_post`` reads the body
    off the handler (``read_body``) instead of taking it as an
    argument.
    """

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


class _FakeSession:
    """Session stand-in that accepts the mode/YOLO attribute writes."""

    mode = "manual"

    def sync_webui_metadata(self, *args, **kwargs):
        pass


@pytest.fixture
def clean_pending():
    with tools.approval._lock:
        saved_pending = dict(tools.approval._pending)
        saved_queues = {k: list(v) for k, v in tools.approval._gateway_queues.items()}
        tools.approval._pending.clear()
        tools.approval._gateway_queues.clear()
    yield
    with tools.approval._lock:
        tools.approval._pending.clear()
        tools.approval._pending.update(saved_pending)
        tools.approval._gateway_queues.clear()
        tools.approval._gateway_queues.update(saved_queues)


# ── I-1: the minted id must land on the live gateway entry ──────────────────

def test_gateway_entry_carries_the_minted_approval_id(clean_pending):
    """I-1: the SDK's gateway entry gets the SAME id the event carries.

    In production the repo-owned ``_pending`` queue is empty: the live
    approval lives in ``tools.approval._gateway_queues`` as an
    ``_ApprovalEntry`` whose ``.data`` dict is what the notify callback
    receives.  Without the backfill the id only ever lived in the streamed
    event, so the by-id pop in routes.py had nothing to pop.
    """
    session_id = "s-i1-gateway"
    entry = tools.approval._ApprovalEntry({
        "command": "rm -rf /tmp/x",
        "pattern_key": "recursive delete",
        "pattern_keys": ["recursive delete"],
        "description": "recursive delete",
    })
    request_id = entry.data["request_id"]
    with tools.approval._lock:
        tools.approval._gateway_queues.setdefault(sdk_session_key(session_id), []).append(entry)

    # The notify callback's payload is a copy of the entry's data.
    data = dict(entry.data)
    aid = streaming._stamp_gateway_approval_id(session_id, data)
    assert aid
    # The gateway entry itself now carries the id...
    assert entry.data.get("approval_id") == aid
    # ...and it is the SAME id the streamed event carries.
    assert data["approval_id"] == aid


def test_gateway_stamp_is_idempotent(clean_pending):
    """I-1: a second stamp must not mint a second id for the same entry."""
    session_id = "s-i1-idem"
    entry = tools.approval._ApprovalEntry({"command": "ls", "description": "list"})
    with tools.approval._lock:
        tools.approval._gateway_queues.setdefault(sdk_session_key(session_id), []).append(entry)

    data = dict(entry.data)
    first = streaming._stamp_gateway_approval_id(session_id, data)
    data2 = dict(entry.data)
    second = streaming._stamp_gateway_approval_id(session_id, data2)
    assert first == second
    assert entry.data["approval_id"] == first


def test_gateway_stamp_preserves_a_preexisting_id(clean_pending):
    """I-1: an id already on the entry is reused, never replaced."""
    session_id = "s-i1-pre"
    entry = tools.approval._ApprovalEntry({
        "command": "ls", "description": "list", "approval_id": "keep-me",
    })
    with tools.approval._lock:
        tools.approval._gateway_queues.setdefault(sdk_session_key(session_id), []).append(entry)

    data = dict(entry.data)
    assert streaming._stamp_gateway_approval_id(session_id, data) == "keep-me"
    assert entry.data["approval_id"] == "keep-me"


def test_gateway_stamp_without_an_entry_still_returns_an_id(clean_pending):
    """I-1: no gateway entry (or no SDK) must still yield a usable id."""
    assert streaming._stamp_gateway_approval_id("s-i1-none", {"command": "ls"})
    assert streaming._stamp_gateway_approval_id("s-i1-none", {})


def test_gateway_stamp_matches_by_request_id(clean_pending):
    """I-1: the entry is found by the SAME request_id the event carries."""
    session_id = "s-i1-rid"
    wanted = tools.approval._ApprovalEntry({
        "command": "ls", "description": "list", "request_id": "rid-wanted",
    })
    other = tools.approval._ApprovalEntry({
        "command": "pwd", "description": "pwd", "request_id": "rid-other",
    })
    with tools.approval._lock:
        tools.approval._gateway_queues.setdefault(sdk_session_key(session_id), []).append(other)
        tools.approval._gateway_queues[sdk_session_key(session_id)].append(wanted)

    data = {"request_id": "rid-wanted", "command": "ls"}
    aid = streaming._stamp_gateway_approval_id(session_id, data)
    assert wanted.data.get("approval_id") == aid
    # The unrelated entry must NOT be stamped.
    assert "approval_id" not in other.data


def test_event_payload_and_gateway_entry_share_one_id(clean_pending):
    """I-1 (end-to-end): event payload id == gateway entry id.

    This is the property the whole id pipeline rests on: respond's by-id
    pop, the give-up monitor, the replay marker and the replay filter all
    pair on ONE id.
    """
    session_id = "s-i1-e2e"
    entry = tools.approval._ApprovalEntry({
        "command": "curl evil", "description": "network",
    })
    with tools.approval._lock:
        tools.approval._gateway_queues.setdefault(sdk_session_key(session_id), []).append(entry)

    event_data = dict(entry.data)
    aid = streaming._stamp_gateway_approval_id(session_id, event_data)
    event_data.setdefault("approval_id", aid)
    assert event_data["approval_id"] == entry.data["approval_id"]


def test_gateway_stamp_shares_the_pending_queue_id(clean_pending):
    """I-1: both queues carry ONE id, not one id each.

    The notify callback resolves the repo-owned ``_pending`` entry's id
    first and then hands it to the gateway stamper as the preferred id,
    so the streamed event, the ``_pending`` entry and the live gateway
    entry all carry the SAME id.
    """
    session_id = "s-i1-both"
    entry = tools.approval._ApprovalEntry({"command": "ls", "description": "l"})
    with tools.approval._lock:
        tools.approval._gateway_queues.setdefault(sdk_session_key(session_id), []).append(entry)
        tools.approval._pending[sdk_session_key(session_id)] = [
            {"request_id": entry.data["request_id"], "command": "ls"},
        ]

    data = dict(entry.data)
    with tools.approval._lock:
        pending_id = streaming._stamp_pending_approval_id(
            streaming._pending_approval_entry(
                tools.approval._pending.get(sdk_session_key(session_id)),
                data.get("request_id")))
    aid = streaming._stamp_gateway_approval_id(session_id, data, pending_id)
    assert aid == pending_id
    assert entry.data["approval_id"] == pending_id
    assert tools.approval._pending[sdk_session_key(session_id)][0]["approval_id"] == pending_id


def test_gateway_stamp_never_touches_an_unrelated_entry(clean_pending):
    """I-1: an entry that already has an id is left alone."""
    session_id = "s-i1-untouched"
    stamped = tools.approval._ApprovalEntry({
        "command": "ls", "description": "l", "approval_id": "already-set",
    })
    fresh = tools.approval._ApprovalEntry({"command": "pwd", "description": "p"})
    with tools.approval._lock:
        tools.approval._gateway_queues.setdefault(sdk_session_key(session_id), []).append(stamped)
        tools.approval._gateway_queues[sdk_session_key(session_id)].append(fresh)

    data = {"request_id": fresh.data["request_id"], "command": "pwd"}
    aid = streaming._stamp_gateway_approval_id(session_id, data)
    assert fresh.data["approval_id"] == aid
    assert stamped.data["approval_id"] == "already-set"


def test_gateway_stamp_does_not_deadlock_on_the_module_lock(clean_pending):
    """I-1: the module lock is plain (non-reentrant) — never re-taken.

    The notify callback takes ``tools.approval._lock`` to resolve the
    repo-owned ``_pending`` entry's id and then releases it BEFORE the
    gateway stamper takes the lock again.  This test runs that exact
    sequence on a worker thread: if the lock were taken twice, the
    thread would block forever and the join timeout would fire.
    """
    session_id = "s-i1-lock"
    entry = tools.approval._ApprovalEntry({"command": "ls", "description": "l"})
    with tools.approval._lock:
        tools.approval._gateway_queues.setdefault(sdk_session_key(session_id), []).append(entry)
        tools.approval._pending[sdk_session_key(session_id)] = [
            {"request_id": entry.data["request_id"], "command": "ls"},
        ]

    result = {}

    def _worker():
        data = dict(entry.data)
        with tools.approval._lock:
            pending_id = streaming._stamp_pending_approval_id(
                streaming._pending_approval_entry(
                    tools.approval._pending.get(sdk_session_key(session_id)),
                    data.get("request_id")))
        result["aid"] = streaming._stamp_gateway_approval_id(
            session_id, data, pending_id)

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    worker.join(timeout=10)
    assert not worker.is_alive(), "the approval module lock was taken twice"
    assert result.get("aid")
    assert entry.data["approval_id"] == result["aid"]


# ── I-2: a click that misses its entry must not report applied ─────────────

def test_applied_false_when_clicked_id_is_not_the_popped_entry(
        clean_pending, monkeypatch):
    """I-2: the oldest-entry fallback must not report a false grant.

    The request named approval_id 'a1' but the queue only held a stale
    'a2'.  The fallback pops 'a2' -- an entry the click did NOT land on --
    so the click must be reported as not applied.
    """
    monkeypatch.setattr(routes, "resolve_gateway_approval", lambda *a, **k: 0)
    with tools.approval._lock:
        tools.approval._pending[sdk_session_key("s2")] = [
            {"approval_id": "a2", "command": "ls", "pattern_keys": ["ls"]},
        ]
    h = _FakeHandler()
    routes._handle_approval_respond(
        h, {"session_id": "s2", "choice": "session", "approval_id": "a1"})
    assert h.status == 200
    assert h.payload()["applied"] is False


def test_stale_entry_does_not_write_a_session_allowlist(
        clean_pending, monkeypatch):
    """I-2: no approve_session() for an entry the click did not land on.

    This is the scenario-4 divergence: the agent never received the
    approval, but the frontend would write an allowlist for it.
    """
    monkeypatch.setattr(routes, "resolve_gateway_approval", lambda *a, **k: 0)
    approved = []
    monkeypatch.setattr(routes, "approve_session",
                        lambda sid, key: approved.append((sid, key)))
    with tools.approval._lock:
        tools.approval._pending[sdk_session_key("s2")] = [
            {"approval_id": "a2", "command": "ls", "pattern_keys": ["ls"]},
        ]
    h = _FakeHandler()
    routes._handle_approval_respond(
        h, {"session_id": "s2", "choice": "session", "approval_id": "a1"})
    assert approved == [], "an unrelated entry must not be allowlisted"


def test_stale_entry_does_not_write_a_permanent_allowlist(
        clean_pending, monkeypatch):
    """I-2: the 'always' branch must not persist an unrelated entry."""
    monkeypatch.setattr(routes, "resolve_gateway_approval", lambda *a, **k: 0)
    approved = []
    permanent = []
    monkeypatch.setattr(routes, "approve_session",
                        lambda sid, key: approved.append((sid, key)))
    monkeypatch.setattr(routes, "approve_permanent",
                        lambda key: permanent.append(key))
    monkeypatch.setattr(routes, "save_permanent_allowlist", lambda *a: None)
    with tools.approval._lock:
        tools.approval._pending[sdk_session_key("s2")] = [
            {"approval_id": "a2", "command": "ls", "pattern_keys": ["ls"]},
        ]
    h = _FakeHandler()
    routes._handle_approval_respond(
        h, {"session_id": "s2", "choice": "always", "approval_id": "a1"})
    assert approved == []
    assert permanent == []


def test_matching_entry_still_reports_applied(clean_pending, monkeypatch):
    """I-2 (no regression): a click that DID land on its entry applies."""
    monkeypatch.setattr(routes, "resolve_gateway_approval", lambda *a, **k: 0)
    with tools.approval._lock:
        tools.approval._pending[sdk_session_key("s2")] = [
            {"approval_id": "a2", "command": "ls", "pattern_keys": ["ls"]},
            {"approval_id": "a1", "command": "pwd", "pattern_keys": ["pwd"]},
        ]
    h = _FakeHandler()
    routes._handle_approval_respond(
        h, {"session_id": "s2", "choice": "session", "approval_id": "a1"})
    assert h.payload()["applied"] is True


def test_legacy_client_without_approval_id_still_applies(
        clean_pending, monkeypatch):
    """I-2 (no regression): old clients send no approval_id at all.

    The oldest-entry fallback exists for them; the click must still count
    as applied.
    """
    monkeypatch.setattr(routes, "resolve_gateway_approval", lambda *a, **k: 0)
    with tools.approval._lock:
        tools.approval._pending[sdk_session_key("s2")] = [
            {"approval_id": "a2", "command": "ls", "pattern_keys": ["ls"]},
        ]
    h = _FakeHandler()
    routes._handle_approval_respond(
        h, {"session_id": "s2", "choice": "session"})
    assert h.payload()["applied"] is True


def test_stale_entry_still_resolves_the_gateway(clean_pending, monkeypatch):
    """I-2: resolve_gateway_approval must still run unchanged.

    It is the primary unblock signal for the agent thread; the stale-entry
    guard must not disable it.
    """
    calls = []
    monkeypatch.setattr(routes, "resolve_gateway_approval",
                        lambda *a, **k: calls.append((a, k)) or 0)
    with tools.approval._lock:
        tools.approval._pending[sdk_session_key("s2")] = [
            {"approval_id": "a2", "command": "ls", "pattern_keys": ["ls"]},
        ]
    h = _FakeHandler()
    routes._handle_approval_respond(
        h, {"session_id": "s2", "choice": "session", "approval_id": "a1"})
    assert calls, "resolve_gateway_approval must still be called"
    # The SDK key, not the bare WebUI session id, is what the agent thread
    # registered and is waiting on.
    assert calls[0][0][0] == sdk_session_key("s2")
    assert calls[0][0][1] == "session"
    assert calls[0][1].get("resolve_all") is False


# ── I-3: the YOLO switch must not be reported as a timeout ─────────────────

def _yolo_session(monkeypatch, sid):
    """Prepare a session with one pending approval and a live stream."""
    stream = ReplayableStream()
    monkeypatch.setattr(routes, "get_session", lambda s: _FakeSession())
    monkeypatch.setattr(routes.stream_manager, "get_stream_id", lambda s: "st-yolo")
    monkeypatch.setattr(routes.stream_manager, "get_stream_by_id", lambda s: stream)
    return stream


def test_yolo_switch_stamps_a_non_timeout_marker(clean_pending, monkeypatch):
    """I-3: the YOLO switch must stamp approval_resolved{reason: yolo}.

    The UI shows the "timed out; the command was not allowed" notice only
    for reason 'timeout'.  YOLO auto-approved the command, so the marker
    must carry a different reason.
    """
    sid = "s-yolo"
    stream = _yolo_session(monkeypatch, sid)
    monkeypatch.setattr(routes, "enable_session_yolo", lambda s: None)
    monkeypatch.setattr(routes, "resolve_gateway_approval",
                        lambda *a, **k: 1)
    with tools.approval._lock:
        tools.approval._pending[sdk_session_key(sid)] = [
            {"approval_id": "a-yolo", "command": "ls", "pattern_keys": ["ls"]},
        ]

    handler = _FakeHandler({"session_id": sid, "mode": "yolo"})
    routes.handle_post(handler, _Parsed("/api/session/mode"))

    markers = [d for e, d in stream.replay() if e == "approval_resolved"]
    assert markers, "the YOLO switch must stamp an approval_resolved marker"
    assert markers[0].get("approval_id") == "a-yolo"
    assert markers[0].get("reason") != "timeout"


def test_yolo_endpoint_stamps_a_non_timeout_marker(clean_pending, monkeypatch):
    """I-3: the backward-compat /api/session/yolo endpoint does the same."""
    sid = "s-yolo-legacy"
    stream = _yolo_session(monkeypatch, sid)
    monkeypatch.setattr(routes, "enable_session_yolo", lambda s: None)
    monkeypatch.setattr(routes, "resolve_gateway_approval",
                        lambda *a, **k: 1)
    with tools.approval._lock:
        tools.approval._pending[sdk_session_key(sid)] = [
            {"approval_id": "a-yolo-legacy", "command": "ls",
             "pattern_keys": ["ls"]},
        ]

    handler = _FakeHandler({"session_id": sid, "enabled": True})
    routes.handle_post(handler, _Parsed("/api/session/yolo"))

    markers = [d for e, d in stream.replay() if e == "approval_resolved"]
    assert markers, "the YOLO endpoint must stamp an approval_resolved marker"
    assert markers[0].get("approval_id") == "a-yolo-legacy"
    assert markers[0].get("reason") != "timeout"


def test_yolo_marker_carries_the_yolo_reason(clean_pending, monkeypatch):
    """I-3: the marker reason is exactly 'yolo', not just "not timeout".

    The frontend's timeout notice fires only for reason 'timeout'; the
    marker must therefore name the resolution that actually happened.
    """
    sid = "s-yolo-reason"
    stream = _yolo_session(monkeypatch, sid)
    monkeypatch.setattr(routes, "enable_session_yolo", lambda s: None)
    monkeypatch.setattr(routes, "resolve_gateway_approval",
                        lambda *a, **k: 1)
    with tools.approval._lock:
        tools.approval._pending[sdk_session_key(sid)] = [
            {"approval_id": "a-yolo-reason", "command": "ls",
             "pattern_keys": ["ls"]},
        ]

    handler = _FakeHandler({"session_id": sid, "mode": "yolo"})
    routes.handle_post(handler, _Parsed("/api/session/mode"))

    markers = [d for e, d in stream.replay() if e == "approval_resolved"]
    assert markers[0].get("reason") == "yolo"


def test_yolo_marker_names_the_gateway_entry_id(clean_pending, monkeypatch):
    """I-3: the marker carries the id the STREAMED APPROVAL carried.

    In production the live approval lives in the SDK's gateway queue,
    not in the repo-owned ``_pending`` queue, so the YOLO switch must
    read the id from the gateway entry too -- otherwise the marker
    cannot pair with the approval event and the monitor's marker
    re-check cannot suppress its duplicate timeout stamp.
    """
    sid = "s-yolo-gateway"
    stream = _yolo_session(monkeypatch, sid)
    monkeypatch.setattr(routes, "enable_session_yolo", lambda s: None)
    monkeypatch.setattr(routes, "resolve_gateway_approval",
                        lambda *a, **k: 1)
    entry = tools.approval._ApprovalEntry({
        "command": "ls", "description": "list", "approval_id": "a-gw",
    })
    with tools.approval._lock:
        tools.approval._gateway_queues.setdefault(sdk_session_key(sid), []).append(entry)

    handler = _FakeHandler({"session_id": sid, "mode": "yolo"})
    routes.handle_post(handler, _Parsed("/api/session/mode"))

    markers = [d for e, d in stream.replay() if e == "approval_resolved"]
    assert markers, "the YOLO switch must stamp an approval_resolved marker"
    assert markers[0].get("approval_id") == "a-gw"
    assert markers[0].get("reason") != "timeout"


def test_yolo_marker_suppresses_the_giveup_monitor_stamp(
        clean_pending, monkeypatch):
    """I-3: the monitor must not add a duplicate timeout stamp.

    The monitor's marker re-check is keyed by approval_id: a yolo marker
    for the same id means the approval was resolved by the YOLO switch, so
    the monitor must not stamp 'timeout' on top of it.
    """
    monkeypatch.setattr(streaming, "_APPROVAL_GIVEUP_POLL_S", 0.01)
    monkeypatch.setattr(streaming, "_APPROVAL_GIVEUP_MARGIN_S", 0.05)
    monkeypatch.setattr(tools.approval, "_get_approval_timeout", lambda: 0)
    monkeypatch.setattr(tools.approval, "list_gateway_approvals", lambda s: [])

    q = ReplayableStream()
    q.put("approval_resolved", {"approval_id": "a1", "reason": "yolo"})
    streaming._start_approval_giveup_monitor(
        q, q.put, "s-yolo-monitor", {"approval_id": "a1", "request_id": "r1"},
        threading.Event())
    time.sleep(0.2)
    hits = [d for e, d in q.replay()
            if e == "approval_resolved" and (d or {}).get("approval_id") == "a1"]
    assert len(hits) == 1, f"the monitor must not stamp over the yolo marker: {hits}"
    assert hits[0].get("reason") == "yolo"


class _Parsed:
    """Minimal stand-in for the parsed request object handle_post expects."""

    def __init__(self, path):
        self.path = path
        self.query = ""
