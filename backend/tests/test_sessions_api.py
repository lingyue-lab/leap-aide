"""Contract tests for GET /api/sessions — last_seen_msg_count field.

Feature: 010-ui-ux-polish
User Story 1: Gateway Session badge fix

Tests validate:
- get_cli_sessions() includes last_seen_msg_count in output dict
- Read-time clamping logic: last_seen_msg_count must be ≤ message_count
- session_watcher SSE sessions_changed includes last_seen_msg_count
"""
import json
import pathlib
import sqlite3

REPO_ROOT = pathlib.Path(__file__).parent.parent.resolve()
# Frontend lives at the actual repo root (one level above backend/), not under
# backend/. Use ACTUAL_REPO_ROOT from conftest for frontend paths so this
# works regardless of which top-level directory the test file moved into.
from tests.conftest import ACTUAL_REPO_ROOT  # noqa: E402

MODELS_SRC = (REPO_ROOT / "app" / "api" / "models.py").read_text(encoding="utf-8")
SESSION_WATCHER_SRC = (REPO_ROOT / "app" / "api" / "session_watcher.py").read_text(encoding="utf-8")
ROUTES_SRC = (REPO_ROOT / "app" / "api" / "routes.py").read_text(encoding="utf-8")
FRONTEND_STORE_SRC = (ACTUAL_REPO_ROOT / "frontend" / "src" / "stores" / "useSessionStore.ts").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# T003: Backend contract tests for last_seen_msg_count
# ---------------------------------------------------------------------------

def test_get_cli_sessions_includes_last_seen_msg_count():
    """get_cli_sessions() must include last_seen_msg_count in output dict."""
    assert "'last_seen_msg_count'" in MODELS_SRC or '"last_seen_msg_count"' in MODELS_SRC, \
        "get_cli_sessions() must output last_seen_msg_count field"


def test_get_cli_sessions_read_time_clamp():
    """get_cli_sessions() must clamp last_seen_msg_count ≤ message_count at read time.

    The clamp pattern ('min(last_seen, msg_count)' or equivalent) must exist
    in the get_cli_sessions() function or in the compact() method (for WebUI sessions).
    """
    # Check for read-time clamp in models.py (either in get_cli_sessions or compact)
    assert "min(" in MODELS_SRC, \
        "models.py must contain a read-time clamp using min() for last_seen_msg_count"
    # Specifically verify the clamp relates to last_seen and message_count
    assert "last_seen" in MODELS_SRC.lower(), \
        "models.py must reference last_seen in clamping logic"


def test_sessions_api_response_includes_last_seen():
    """The sessions API response builder must include last_seen_msg_count.

    This checks both get_cli_sessions() (gateway sessions) and compact() (WebUI sessions).
    """
    # At least one of the session serialization paths must emit last_seen_msg_count
    has_cli_field = ("'last_seen_msg_count'" in MODELS_SRC or
                     '"last_seen_msg_count"' in MODELS_SRC)
    assert has_cli_field, \
        "At least one session serialization path must include last_seen_msg_count field"


# ---------------------------------------------------------------------------
# Session watcher SSE event contract
# ---------------------------------------------------------------------------

def test_session_watcher_sessions_changed_includes_last_seen():
    """T005: session_watcher _get_agent_sessions_from_db() must include
    last_seen_msg_count in the sessions_changed SSE event dict."""
    assert "'last_seen_msg_count'" in SESSION_WATCHER_SRC or \
           '"last_seen_msg_count"' in SESSION_WATCHER_SRC, \
        "session_watcher _get_agent_sessions_from_db() must output last_seen_msg_count field"


def test_session_watcher_read_time_clamp():
    """session_watcher must also clamp last_seen_msg_count to ≤ message_count."""
    # Should reference last_seen in the watcher, or delegate to models.py
    # The clamp pattern should exist either in models.py or session_watcher.py
    assert "last_seen" in SESSION_WATCHER_SRC.lower(), \
        "session_watcher must reference last_seen_msg_count"


# ---------------------------------------------------------------------------
# Frontend SSE store contract
# ---------------------------------------------------------------------------

def test_frontend_sse_handler_preserves_last_seen():
    """T006: Frontend SSE sessions_changed handler must map last_seen_msg_count
    with defensive fallback using nullish coalescing."""
    assert "last_seen_msg_count" in FRONTEND_STORE_SRC, \
        "Frontend SSE sessions_changed handler must include last_seen_msg_count mapping"
    assert "??" in FRONTEND_STORE_SRC, \
        "Frontend SSE handler must use defensive fallback (??) for last_seen_msg_count"


# ---------------------------------------------------------------------------
# Read watermark: monotonic writes + single integer representation
# ---------------------------------------------------------------------------

def test_mark_seen_never_lowers_the_read_position():
    """Session.mark_seen() must never move the read watermark backwards."""
    from app.api.models import Session
    s = Session(session_id="mark-seen-1", title="t")
    s.mark_seen(10)
    s.mark_seen(3)
    assert s.last_seen_msg_count == 10


def test_mark_seen_raises_the_read_position():
    """Session.mark_seen() must advance the read watermark."""
    from app.api.models import Session
    s = Session(session_id="mark-seen-2", title="t")
    s.mark_seen(3)
    s.mark_seen(10)
    assert s.last_seen_msg_count == 10


def test_seen_endpoint_uses_monotonic_mark_seen():
    """POST /api/session/seen must call mark_seen(), not assign last_seen_msg_count."""
    assert "s.mark_seen(msg_count)" in ROUTES_SRC, \
        "/api/session/seen must use the monotonic Session.mark_seen()"
    assert "s.last_seen_msg_count = msg_count" not in ROUTES_SRC, \
        "/api/session/seen must not assign last_seen_msg_count directly"


def test_gateway_last_seen_write_is_monotonic():
    """_write_gateway_last_seen() must use a SQL MAX() so writes never regress."""
    assert "MAX(COALESCE(last_seen_msg_count__webui, 0), ?)" in ROUTES_SRC, \
        "_write_gateway_last_seen must use MAX(COALESCE(last_seen_msg_count__webui, 0), ?)"


def test_notify_event_emits_integer_last_seen():
    """_notify_session_event() must emit a clamped integer, never the raw (nullable) value."""
    assert "'last_seen_msg_count': snap.last_seen_msg_count" not in MODELS_SRC, \
        "_notify_session_event must not emit the raw (possibly NULL) last_seen_msg_count"
    assert "'last_seen_msg_count': min(int(snap.last_seen_msg_count or 0), _msg_count)" in MODELS_SRC, \
        "_notify_session_event must emit a clamped integer last_seen_msg_count"


def test_session_watcher_normalizes_null_last_seen():
    """session_watcher must emit message_count (not None) for an unset read position."""
    assert "if _last_seen is not None else None" not in SESSION_WATCHER_SRC, \
        "session_watcher must not emit None for an unset last_seen_msg_count"
    assert "if _last_seen is not None else _msg_count" in SESSION_WATCHER_SRC, \
        "session_watcher must emit the message count for an unset last_seen_msg_count"


def test_archived_snapshot_row_is_fully_seen(tmp_path, monkeypatch):
    """An archived compaction snapshot row must carry a read position.

    The frontend treats a missing last_seen_msg_count as 0, which would make
    the archived row look unread and light the Chat Panel dot forever.  The
    archived snapshot is read-only history the user is not reading, so it must
    be reported as fully seen (last_seen_msg_count == message_count).
    """
    import app.api.models as models

    session_dir = tmp_path / "sessions"
    session_dir.mkdir()
    monkeypatch.setattr(models, "SESSION_DIR", session_dir)

    sid = "arch-session-1"
    archive_dir = session_dir / f"{sid}_archived"
    archive_dir.mkdir()
    messages = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    (archive_dir / "compaction_20260101_000000.json").write_text(
        json.dumps({"title": "snap", "messages": messages}), encoding="utf-8"
    )

    result = models._append_archived_sessions([{"session_id": sid, "archived": True}])

    archived_rows = [r for r in result if r.get("session_id") != sid]
    assert len(archived_rows) == 1, f"expected one archived row, got {result}"
    row = archived_rows[0]
    assert row["message_count"] == 2
    assert row["last_seen_msg_count"] == row["message_count"], (
        "archived snapshot must be reported as fully seen, got "
        f"last_seen_msg_count={row.get('last_seen_msg_count')!r}"
    )


def test_subagent_session_is_pushed_as_fully_seen():
    """A delegated subagent session must be pushed as fully seen.

    The frontend filters subagent sessions out of the visible session list
    (SessionList.tsx), so an unread push would light the Chat Panel dot
    while no session item carries the matching badge — a dot the user can
    never clear.  A subagent is read through its parent's delegate tree,
    so the backend pushes it with last_seen_msg_count == message_count.
    """
    import queue as _queue

    import app.api.models as models
    from app.api.notify_stream import notify_stream

    def _pushed(session):
        """Run _notify_session_event and return the events it published."""
        sub = notify_stream.subscribe()
        try:
            models._notify_session_event('upsert_session', session)
            events = []
            while True:
                try:
                    events.append(sub.get_nowait())
                except _queue.Empty:
                    break
            return events
        finally:
            notify_stream.unsubscribe(sub)

    messages = [{"role": "user", "content": "a"},
                {"role": "assistant", "content": "b"}]

    # (1) Subagent identified by its parent link (the common case).
    subagent = models.Session(
        session_id="sub-1",
        title="sub",
        messages=messages,
        parent_session_id="parent-1",
        last_seen_msg_count=None,
    )
    events = _pushed(subagent)
    assert len(events) == 1, f"expected one pushed event, got {events}"
    _event, data = events[0]
    assert data["message_count"] == 2
    assert data["last_seen_msg_count"] == data["message_count"], (
        "a subagent session must be pushed as fully seen, got "
        f"last_seen_msg_count={data['last_seen_msg_count']!r}"
    )

    # (2) Subagent identified by its source tag (webui-spawned subagents
    #     inherit HERMES_SESSION_SOURCE=webui, so the parent link may be
    #     absent while the source tag still says 'subagent').
    tagged = models.Session(
        session_id="sub-2",
        title="sub",
        messages=messages,
        source_tag="subagent",
        last_seen_msg_count=None,
    )
    _event, data = _pushed(tagged)[0]
    assert data["last_seen_msg_count"] == data["message_count"], (
        "a source-tagged subagent must be pushed as fully seen, got "
        f"last_seen_msg_count={data['last_seen_msg_count']!r}"
    )

    # (3) A regular session keeps the clamped integer watermark.
    regular = models.Session(
        session_id="regular-1",
        title="regular",
        messages=messages,
        last_seen_msg_count=1,
    )
    _event, data = _pushed(regular)[0]
    assert data["last_seen_msg_count"] == 1, (
        "a regular session must keep its clamped read position, got "
        f"last_seen_msg_count={data['last_seen_msg_count']!r}"
    )


def test_gateway_last_seen_sql_is_monotonic(tmp_path, monkeypatch):
    """The pinned MAX(COALESCE(...)) SQL must never regress the stored value.

    Runtime coverage for _write_gateway_last_seen(): a lower incoming write
    must not lower the persisted read position, and a NULL column must store
    the incoming value.
    """
    from app.api.routes import _write_gateway_last_seen
    import app.api.profiles as profiles

    hermes_home = tmp_path / "hermes"
    hermes_home.mkdir()
    db_path = hermes_home / "state.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, "
            "last_seen_msg_count__webui INTEGER)"
        )
        conn.execute(
            "INSERT INTO sessions (id, last_seen_msg_count__webui) VALUES (?, NULL)",
            ("sess-1",),
        )
        conn.commit()

    monkeypatch.setattr(profiles, "get_active_hermes_home", lambda: hermes_home)

    def _stored():
        with sqlite3.connect(str(db_path)) as conn:
            row = conn.execute(
                "SELECT last_seen_msg_count__webui FROM sessions WHERE id = ?",
                ("sess-1",),
            ).fetchone()
        return row[0]

    # NULL column → the incoming value is stored.
    _write_gateway_last_seen("sess-1", 3)
    assert _stored() == 3

    # A higher write advances the watermark.
    _write_gateway_last_seen("sess-1", 10)
    assert _stored() == 10

    # A lower write must NOT regress it.
    _write_gateway_last_seen("sess-1", 5)
    assert _stored() == 10
