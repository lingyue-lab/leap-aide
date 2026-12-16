"""Regression tests for WebUI display timestamps (issue #135).

Consecutive user messages are merged by ``_sanitize_messages_for_api()``
before the agent receives them, so the agent result can be shorter than the
WebUI/DB transcript.  Timestamp stamping and ``__webui`` backfill must key off
message identity — not list position — or a timestamp lands on an unrelated
row (e.g. a ``delegate_task`` tool message showing the time of a much older
user message).
"""

import pytest

import app.api.models as models
from app.api.models import Session, _close_session_db, _get_session_db
from app.api.streaming import (
    _new_turn_start_index,
    _stamp_timestamps_forward_backward,
)
from tests.conftest import TEST_STATE_DIR


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    """Per-test state.db/DIR isolation, mirroring test_issue856."""
    fake_home = tmp_path / "hermes_home"
    fake_home.mkdir()
    session_dir = tmp_path / "sessions"
    session_dir.mkdir()

    monkeypatch.setenv("HERMES_HOME", str(fake_home))
    monkeypatch.setenv("HERMES_BASE_HOME", str(fake_home))
    monkeypatch.setattr(models, "SESSION_DIR", session_dir)
    monkeypatch.setattr(models, "SESSION_INDEX_FILE", session_dir / "_index.json")
    # The default hermes-home path is captured at import time, so the env vars
    # above alone do not redirect the singleton. Point it at a per-test file.
    monkeypatch.setattr(models, "_resolve_state_db_path", lambda: fake_home / "state.db")
    assert models._resolve_state_db_path() != (TEST_STATE_DIR / "state.db")
    try:
        _close_session_db()
    except BaseException:
        pass
    models.SESSIONS.clear()

    yield

    try:
        _close_session_db()
    except BaseException:
        pass
    models.SESSIONS.clear()


# ── Stamping boundary ─────────────────────────────────────────────────────


def test_turn_start_skips_merged_history():
    """The boundary is the new user message, not the unmerged pre-run length."""
    history = [
        # Three consecutive user rows were merged into this one message.
        {"role": "user", "content": "first\n继续\n继续"},
        {"role": "assistant", "content": "history answer"},
        {"role": "tool", "content": "{}", "tool_name": "terminal"},
    ]
    new_user = {"role": "user", "content": "[Workspace: /w] new question"}
    new_assistant = {"role": "assistant", "content": "new answer"}
    new_tool = {"role": "tool", "content": "{}", "tool_name": "terminal"}
    messages = [*history, new_user, new_assistant, new_tool]

    # Pre-run s.messages had 2 more entries (the unmerged user rows), so the
    # old boundary was 5 — past both first new messages.
    start = _new_turn_start_index(messages, "new question", fallback=5)
    assert start == 3

    _stamp_timestamps_forward_backward(
        messages, start, [1000.0, 1001.0, 1002.0],
    )
    assert new_user["timestamp__webui"] == 1000.0
    assert new_assistant["timestamp__webui"] == 1001.0
    assert new_tool["timestamp__webui"] == 1002.0
    assert not any("timestamp__webui" in _m for _m in history)


def test_turn_start_ignores_newer_mid_turn_user_message():
    """A /steer user message is newer but is not this turn's starting point."""
    messages = [
        {"role": "user", "content": "do X"},
        {"role": "assistant", "content": "working"},
        {"role": "user", "content": "also do Y"},
    ]
    assert _new_turn_start_index(messages, "do X", fallback=99) == 0


def test_turn_start_ignores_list_shaped_content_blocks():
    """Multimodal/user-block content is flattened before matching."""
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "do X"}]},
        {"role": "assistant", "content": "working"},
    ]
    assert _new_turn_start_index(messages, "do X", fallback=99) == 0


def test_turn_start_falls_back_when_message_is_absent():
    messages = [{"role": "assistant", "content": "..."}]
    assert _new_turn_start_index(messages, "missing", fallback=7) == 7


# ── __webui backfill alignment ───────────────────────────────────────────


def test_sync_backfills_each_row_by_identity_not_position(isolated_state):
    """A shorter sanitized list must not shift timestamps onto wrong rows.

    This is the exact shape from the reported session: three consecutive user
    rows (two failed turns left them behind) are merged into one before the
    agent runs, so the in-memory list is 2 entries shorter than state.db.
    """
    sid = "tsalign135"
    db = _get_session_db()
    assert db is not None
    db.create_session(sid, "webui")

    rows = [
        ("user", "first", 1000.0),
        ("user", "继续", 1001.0),
        ("user", "继续", 1002.0),
        ("assistant", "a1", 1003.0),
        ("tool", "t1", 1004.0),
        ("user", "new", 1005.0),
        ("assistant", "a2", 1006.0),
        ("tool", "t2", 1007.0),
    ]
    for role, content, ts in rows:
        db.append_message(
            session_id=sid, role=role, content=content, timestamp=ts,
        )

    # The agent result: merged history (role+timestamp of the first row) plus
    # the new tail.  Every message carries its own display timestamp.
    messages = [
        {"role": "user", "content": "first\n继续\n继续", "timestamp": 1000.0},
        {"role": "assistant", "content": "a1", "timestamp": 1003.0},
        {"role": "tool", "content": "t1", "timestamp": 1004.0},
        {"role": "user", "content": "new", "timestamp": 1005.0},
        {"role": "assistant", "content": "a2", "timestamp": 1006.0},
        {"role": "tool", "content": "t2", "timestamp": 1007.0},
    ]
    for message in messages:
        message["timestamp__webui"] = message["timestamp"] + 0.5

    Session(session_id=sid, messages=messages).sync_webui_metadata()

    stored = db._conn.execute(
        "SELECT id, timestamp, timestamp__webui FROM messages "
        "WHERE session_id = ? AND active = 1 ORDER BY id",
        (sid,),
    ).fetchall()
    assert len(stored) == len(rows)

    # Each row either keeps its own display timestamp or stays unset when it
    # was merged away; no row may inherit a neighbour's value.
    for row_id, timestamp, timestamp__webui in stored:
        if timestamp__webui is None:
            assert timestamp in (1001.0, 1002.0), (
                f"row {row_id} (ts={timestamp}) unexpectedly unset"
            )
        else:
            assert timestamp__webui == timestamp + 0.5, (
                f"row {row_id} (ts={timestamp}) got {timestamp__webui}"
            )
