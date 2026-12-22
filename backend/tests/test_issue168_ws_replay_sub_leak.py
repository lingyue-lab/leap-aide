"""
Regression tests for leap-aide issue #168: WS replay subscription slot leak.

`_drain_queue` must reclaim its `replay_subs` slot when it consumes the
`None` stream-close sentinel, so a closed stream can never pin a replay
subscription slot forever.
"""

import pathlib
import queue

import pytest

import app.api.ws_events as ws_events
from app.api.config import WS_MAX_REPLAY_SUBS
from app.api.stream_manager import stream_manager


class _FakeSession:
    """Minimal session stub — `begin_stream` only reads `.session_id`.

    The begin_stream notify failure is swallowed by stream_manager's own
    try/except, so no other session attributes are needed.
    """

    def __init__(self, session_id: str):
        self.session_id = session_id


@pytest.fixture(autouse=True)
def _isolate_stream_state():
    """Snapshot stream_manager maps, restore them after each test.

    Prevents cross-test pollution from streams created by these cases.
    """
    streams_snapshot = dict(stream_manager._streams)
    session_streams_snapshot = dict(stream_manager._session_streams)
    yield
    stream_manager._streams.clear()
    stream_manager._streams.update(streams_snapshot)
    stream_manager._session_streams.clear()
    stream_manager._session_streams.update(session_streams_snapshot)


def test_sentinel_reclaims_slot(monkeypatch):
    frames = []
    monkeypatch.setattr(ws_events, "_ws_send_json",
                        lambda sock, obj: (frames.append(obj), True)[1])
    replay_subs: dict[str, queue.Queue] = {}
    stream_manager.begin_stream(_FakeSession("sess-168-a"))
    ws_events._subscribe_replay(object(), "sess-168-a", replay_subs)
    assert "sess-168-a" in replay_subs
    q = replay_subs["sess-168-a"]
    q.put(("token", {"text": "x"}))
    q.put(None)                       # ReplayableStream.close() sentinel
    count = ws_events._drain_queue(q, object(), channel="replay",
                                   session_id="sess-168-a",
                                   replay_subs=replay_subs)
    assert count == 1                 # sentinel itself sends no frame
    assert "sess-168-a" not in replay_subs
    assert frames[-1]["event"] == "token"


def test_drain_send_failure_is_not_stream_close(monkeypatch):
    monkeypatch.setattr(ws_events, "_ws_send_json", lambda sock, obj: False)
    replay_subs: dict[str, queue.Queue] = {}
    stream_manager.begin_stream(_FakeSession("sess-168-b"))
    ws_events._subscribe_replay(object(), "sess-168-b", replay_subs)
    q = replay_subs["sess-168-b"]
    q.put(("token", {"text": "x"}))
    q.put(None)
    count = ws_events._drain_queue(q, object(), channel="replay",
                                   session_id="sess-168-b",
                                   replay_subs=replay_subs)
    assert count == 0                 # send failed before any frame went out
    assert "sess-168-b" in replay_subs  # slot kept for the loop's finally cleanup


def test_unsubscribe_unknown_session_is_idempotent(monkeypatch):
    frames = []
    monkeypatch.setattr(ws_events, "_ws_send_json",
                        lambda sock, obj: (frames.append(obj), True)[1])
    replay_subs: dict[str, queue.Queue] = {}
    ws_events._handle_client_message(
        object(), b'{"type":"unsubscribe_replay","session_id":"ghost"}', replay_subs)
    assert replay_subs == {}
    assert frames == []


def test_unsubscribe_tracked_session_removes_slot(monkeypatch):
    frames = []
    monkeypatch.setattr(ws_events, "_ws_send_json",
                        lambda sock, obj: (frames.append(obj), True)[1])
    replay_subs: dict[str, queue.Queue] = {}
    stream_manager.begin_stream(_FakeSession("sess-168-unsub"))
    ws_events._subscribe_replay(object(), "sess-168-unsub", replay_subs)
    assert "sess-168-unsub" in replay_subs
    ws_events._handle_client_message(
        object(), b'{"type":"unsubscribe_replay","session_id":"sess-168-unsub"}', replay_subs)
    assert "sess-168-unsub" not in replay_subs


def test_sentinel_freed_slot_allows_new_subscription(monkeypatch):
    frames = []
    monkeypatch.setattr(ws_events, "_ws_send_json",
                        lambda sock, obj: (frames.append(obj), True)[1])
    replay_subs: dict[str, queue.Queue] = {}
    for i in range(WS_MAX_REPLAY_SUBS):          # fill every slot
        sid = f"sess-168-fill-{i}"
        stream_manager.begin_stream(_FakeSession(sid))
        ws_events._subscribe_replay(object(), sid, replay_subs)
    assert len(replay_subs) == WS_MAX_REPLAY_SUBS
    q = replay_subs["sess-168-fill-0"]
    # end_stream closes the stream and puts the None sentinel into its queue
    stream_manager.end_stream(_FakeSession("sess-168-fill-0"))
    ws_events._drain_queue(q, object(), channel="replay",
                           session_id="sess-168-fill-0", replay_subs=replay_subs)
    assert "sess-168-fill-0" not in replay_subs
    # the freed slot makes room for a brand-new session
    stream_manager.begin_stream(_FakeSession("sess-168-new"))
    ws_events._subscribe_replay(object(), "sess-168-new", replay_subs)
    assert "sess-168-new" in replay_subs
    assert len(replay_subs) <= WS_MAX_REPLAY_SUBS
    assert not any(f.get("event") == "error" for f in frames)


def test_full_limit_still_allows_reuse_of_subscribed_session(monkeypatch):
    frames = []
    monkeypatch.setattr(ws_events, "_ws_send_json",
                        lambda sock, obj: (frames.append(obj), True)[1])
    replay_subs: dict[str, queue.Queue] = {}
    for i in range(WS_MAX_REPLAY_SUBS):
        sid = f"sess-168-r-{i}"
        stream_manager.begin_stream(_FakeSession(sid))
        ws_events._subscribe_replay(object(), sid, replay_subs)
    assert len(replay_subs) == WS_MAX_REPLAY_SUBS
    # a brand-new session is still rejected with the real message
    stream_manager.begin_stream(_FakeSession("sess-168-r-new"))
    frames.clear()
    ws_events._subscribe_replay(object(), "sess-168-r-new", replay_subs)
    assert len(replay_subs) == WS_MAX_REPLAY_SUBS
    err = [f for f in frames if f["event"] == "error"]
    assert err and err[0]["data"]["message"] == "max subscriptions exceeded"
    # re-subscribing an ALREADY-SUBSCRIBED session reuses its slot: no limit check
    frames.clear()
    ws_events._subscribe_replay(object(), "sess-168-r-3", replay_subs)
    assert not any(f["event"] == "error" for f in frames)
    assert any(f["event"] == "replay_start" for f in frames)
    assert len(replay_subs) == WS_MAX_REPLAY_SUBS


def test_stale_entry_cleaned_on_resubscribe(monkeypatch):
    frames = []
    monkeypatch.setattr(ws_events, "_ws_send_json",
                        lambda sock, obj: (frames.append(obj), True)[1])
    replay_subs: dict[str, queue.Queue] = {}
    stream_manager.begin_stream(_FakeSession("sess-168-stale"))
    ws_events._subscribe_replay(object(), "sess-168-stale", replay_subs)
    assert "sess-168-stale" in replay_subs
    # stream ends WITHOUT the queue being drained: entry stays behind (the leak)
    stream_manager.end_stream(_FakeSession("sess-168-stale"))
    frames.clear()
    ws_events._subscribe_replay(object(), "sess-168-stale", replay_subs)
    assert any(f["event"] == "no_stream" for f in frames)
    assert "sess-168-stale" not in replay_subs   # residual slot reclaimed


def test_over_limit_still_allows_reuse_of_subscribed_session(monkeypatch):
    frames = []
    monkeypatch.setattr(ws_events, "_ws_send_json",
                        lambda sock, obj: (frames.append(obj), True)[1])
    replay_subs: dict[str, queue.Queue] = {}
    for i in range(WS_MAX_REPLAY_SUBS + 1):
        sid = f"sess-168-over-{i}"
        stream_manager.begin_stream(_FakeSession(sid))
        replay_subs[sid] = stream_manager.get_stream(sid).subscribe()
    assert len(replay_subs) == WS_MAX_REPLAY_SUBS + 1
    ws_events._subscribe_replay(object(), "sess-168-over-0", replay_subs)
    assert not any(f["event"] == "error" for f in frames)
    assert any(f["event"] == "replay_start" for f in frames)
    assert "sess-168-over-0" in replay_subs
    assert len(replay_subs) == WS_MAX_REPLAY_SUBS + 1


def test_subscribe_on_closed_stream_enqueues_sentinel(monkeypatch):
    frames = []
    monkeypatch.setattr(ws_events, "_ws_send_json",
                        lambda sock, obj: (frames.append(obj), True)[1])
    stream_manager.begin_stream(_FakeSession("sess-168-race"))
    stream = stream_manager.get_stream("sess-168-race")
    stream.close()
    q = stream.subscribe()
    replay_subs = {"sess-168-race": q}
    count = ws_events._drain_queue(q, object(), channel="replay",
                                   session_id="sess-168-race",
                                   replay_subs=replay_subs)
    assert count == 0
    assert "sess-168-race" not in replay_subs


def test_sentinel_does_not_evict_newer_queue(monkeypatch):
    monkeypatch.setattr(ws_events, "_ws_send_json", lambda sock, obj: True)
    old_q: queue.Queue = queue.Queue()
    old_q.put(None)
    new_q: queue.Queue = queue.Queue()
    replay_subs = {"sess-168-swap": new_q}
    ws_events._drain_queue(old_q, object(), channel="replay",
                           session_id="sess-168-swap",
                           replay_subs=replay_subs)
    assert replay_subs.get("sess-168-swap") is new_q


def test_ws_events_loop_wires_replay_subs_into_drain():
    """The loop call site must forward `replay_subs` to `_drain_queue`.

    Every case above calls `_drain_queue` directly, so they all stay green
    even if a future edit drops the kwarg at the loop call site — which
    would silently restore the issue #168 leak at runtime. This asserts
    the wiring in `_ws_events_loop` itself, plus the identity-guarded pop
    inside `_drain_queue`'s sentinel branch.
    """
    src = pathlib.Path(ws_events.__file__).read_text(encoding="utf-8")
    loop_src = src.split("def _ws_events_loop", 1)[1].split("\ndef ", 1)[0]
    drain_args = loop_src.split("_drain_queue(", 1)[1].split(")", 1)[0]
    assert "replay_subs=replay_subs" in drain_args, \
        "_ws_events_loop must pass replay_subs=replay_subs to _drain_queue"
    drain_fn = src.split("def _drain_queue", 1)[1].split("\ndef ", 1)[0]
    sentinel_branch = drain_fn.split("if item is None:", 1)[1].split("event, data = item", 1)[0]
    assert "replay_subs.get(session_id) is q" in sentinel_branch, \
        "the sentinel branch must guard slot reclamation on queue identity"
    assert "replay_subs.pop(session_id, None)" in sentinel_branch, \
        "the stream-close sentinel branch must pop the subscription slot"
