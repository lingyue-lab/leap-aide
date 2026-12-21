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
    count, closed = ws_events._drain_queue(q, object(), channel="replay",
                                           session_id="sess-168-a",
                                           replay_subs=replay_subs)
    assert closed is True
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
    count, closed = ws_events._drain_queue(q, object(), channel="replay",
                                           session_id="sess-168-b",
                                           replay_subs=replay_subs)
    assert closed is False            # peer gone: loop finally cleans up, not the sentinel path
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
    # close one stream: close() puts the None sentinel into its queue
    stream_manager.get_stream("sess-168-fill-0").close()
    q = replay_subs["sess-168-fill-0"]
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


def test_ws_events_loop_wires_replay_subs_into_drain():
    """The loop call site must forward `replay_subs` to `_drain_queue`.

    Every case above calls `_drain_queue` directly, so they all stay green
    even if a future edit drops the kwarg at the loop call site — which
    would silently restore the issue #168 leak at runtime. This asserts
    the wiring in `_ws_events_loop` itself, plus the sentinel's pop.
    """
    src = pathlib.Path(ws_events.__file__).read_text(encoding="utf-8")
    loop_src = src.split("def _ws_events_loop", 1)[1]
    drain_args = loop_src.split("_drain_queue(", 1)[1].split(")", 1)[0]
    assert "replay_subs=replay_subs" in drain_args, \
        "_ws_events_loop must pass replay_subs=replay_subs to _drain_queue"
    assert "replay_subs.pop(session_id, None)" in src, \
        "the stream-close sentinel branch must pop the subscription slot"
