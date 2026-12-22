"""Hermes Web UI -- Session model and in-memory session store."""
import collections
import json
import logging
import os
import queue
import threading
import time
import uuid
from pathlib import Path

import app.api.config as _cfg
from app.api.config import (
    SESSION_DIR, SESSION_INDEX_FILE, SESSIONS, SESSIONS_MAX,
    LOCK, DEFAULT_WORKSPACE, DEFAULT_MODEL, PROJECTS_FILE, HOME,
    get_default_model_for_new_session,
)
from app.api.agent_sessions import read_importable_agent_session_rows
from app.api import approval_state
from app.api.session_keys import sdk_session_key
from app.api.stream_manager import stream_manager

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Stale temp-file cleanup
# ---------------------------------------------------------------------------
# Both Session.sync_webui_metadata() and _write_session_index() use the atomic-write pattern:
#   write to  <path>.tmp.<pid>.<tid>  →  os.replace() to final path
# If the process crashes between write and replace the .tmp file is left
# behind.  Because the name embeds pid + tid, leftover files can never be
# reused by a different process/thread, so they are safe to remove on the
# next startup.  _cleanup_stale_tmp_files() is called from the full-rebuild
# path of _write_session_index (i.e. at first index access / startup) and
# removes any *.tmp.* file whose mtime is older than one hour.
# ---------------------------------------------------------------------------

_STALE_TMP_AGE_SECONDS = 3600  # 1 hour

# Serializes index writers so concurrent Session.sync_webui_metadata() calls cannot race on
# stale baselines while still allowing LOCK to be released before disk I/O.
_INDEX_WRITE_LOCK = threading.RLock()


def _cleanup_stale_tmp_files() -> None:
    """Best-effort removal of stale ``*.tmp.*`` files from SESSION_DIR.

    Only files whose mtime is older than ``_STALE_TMP_AGE_SECONDS`` are
    removed so that in-flight writes from a long-running sibling process
    are not disturbed.  Errors are logged and swallowed — this must never
    prevent startup.
    """
    cutoff = time.time() - _STALE_TMP_AGE_SECONDS
    try:
        for p in SESSION_DIR.glob('*.tmp.*'):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink(missing_ok=True)
                    logger.debug("Cleaned up stale tmp file: %s", p.name)
            except OSError:
                pass  # best-effort
    except Exception:
        pass  # SESSION_DIR may not exist yet; that's fine


def _index_entry_exists(session_id: str, in_memory_ids=None) -> bool:
    """Return True if an index entry still has backing state.

    A session can legitimately exist either as a persisted JSON file or as an
    in-memory Session object that has not been flushed yet.  This helper is used
    to prune stale `_index.json` rows left behind after session-id rotation or
    file removal.
    """
    if not session_id:
        return False
    if in_memory_ids is None:
        with LOCK:
            in_memory_ids = set(SESSIONS.keys())
    if session_id in in_memory_ids:
        return True
    p = SESSION_DIR / f'{session_id}.json'
    return p.exists()


def _write_session_index(updates=None):
    """No-op: state.db is the single source of truth for session listings."""


def _active_session_ids():
    return set(stream_manager.get_active_session_ids())


def _is_streaming_session(session_id, active_session_ids):
    """True iff this session_id currently has an active stream registered.

    `active_session_ids` is the set of session_ids with non-ended streams
    (see stream_manager.get_active_session_ids). Membership check is by
    session_id, not by stream_id.
    """
    return bool(session_id and session_id in active_session_ids)

def _session_sort_timestamp(session):
    if isinstance(session, dict):
        return session.get('last_activity_at') or session.get('updated_at') or 0
    return getattr(session, 'updated_at', 0) or 0


def _find_top_level_json_key(text, key):
    """Return the byte offset of a top-level JSON object key, if present."""
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            start = i
            i += 1
            escaped = False
            chars = []
            while i < n:
                c = text[i]
                if escaped:
                    chars.append(c)
                    escaped = False
                elif c == '\\':
                    escaped = True
                elif c == '"':
                    break
                else:
                    chars.append(c)
                i += 1
            if i >= n:
                return None
            if depth == 1 and ''.join(chars) == key:
                j = i + 1
                while j < n and text[j] in ' \t\r\n':
                    j += 1
                if j < n and text[j] == ':':
                    return start
        elif ch in '{[':
            depth += 1
        elif ch in '}]':
            depth -= 1
        i += 1
    return None


def _read_metadata_json_prefix(path, max_prefix_bytes=65536):
    """Read only the metadata portion before the top-level messages array."""
    buf = ''
    with open(path, 'r', encoding='utf-8') as f:
        while len(buf.encode('utf-8')) < max_prefix_bytes:
            chunk = f.read(4096)
            if not chunk:
                return None
            buf += chunk
            messages_pos = _find_top_level_json_key(buf, 'messages')
            if messages_pos is None:
                continue
            prefix = buf[:messages_pos].rstrip()
            if prefix.endswith(','):
                prefix = prefix[:-1].rstrip()
            return f'{prefix}\n}}'
    return None


def _lookup_index_message_count(session_id):
    """Return the indexed message count without loading the full session file."""
    try:
        entries = json.loads(SESSION_INDEX_FILE.read_text(encoding='utf-8'))
    except Exception:
        return None
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if entry.get('session_id') != session_id:
            continue
        count = entry.get('message_count')
        if isinstance(count, int) and count >= 0:
            return count
        try:
            count = int(count)
        except (TypeError, ValueError):
            return None
        return count if count >= 0 else None
    return None


# ---------------------------------------------------------------------------
# SessionDB singleton — long-lived read-write connection to state.db
# ---------------------------------------------------------------------------

_session_db = None
_session_db_lock = threading.Lock()

def _resolve_state_db_path() -> Path:
    """Resolve the state.db path for the active profile."""
    try:
        from app.api.profiles import get_active_hermes_home
        hermes_home = Path(get_active_hermes_home()).expanduser().resolve()
    except Exception:
        hermes_home = Path(os.getenv('HERMES_HOME', str(Path.home() / '.hermes')))
    return hermes_home / 'state.db'


def _get_session_db():
    """Get or create the shared SessionDB singleton (read-write, WAL mode).

    The connection is opened lazily on first access and reused across all
    requests.  Thread safety is provided by SessionDB's internal
    threading.Lock + SQLite WAL mode.
    """
    global _session_db
    if _session_db is not None:
        return _session_db
    with _session_db_lock:
        if _session_db is not None:
            return _session_db
        try:
            from hermes_state import SessionDB
        except ImportError:
            logger.warning("hermes_state unavailable — falling back to JSON storage")
            return None
        db_path = _resolve_state_db_path()
        try:
            # Always try to open: SessionDB.__init__ creates the file (with
            # schema) if it doesn't exist, so webui's first sync_webui_metadata
            # on a fresh server (or after the test-suite nuke) lands somewhere
            # visible to subsequent reads.  This also keeps /api/sessions from
            # silently dropping webui sessions that exist in the SESSIONS dict
            # but were never persisted because state.db was missing at write
            # time — the list_sessions_rich(source='webui') filter would
            # otherwise exclude them even though they exist in memory.
            _session_db = SessionDB(db_path)
            # Trigger column reconciliation so any newly-added SCHEMA_SQL
            # columns are added to the live DB before we read/write.
            if not _session_db._fts_enabled:
                # read_only path skipped FTS probe — but we're read-write,
                # so _init_schema already ran and _fts_enabled should be set.
                pass
            # Ensure __webui columns exist and have correct types.
            # check_webui_column_types() raises IncompatibleSchemaError on
            # type mismatch — propagate it so the process exits.
            from app.api.webui_schema import check_webui_column_types, ensure_webui_columns, ensure_original_content_webui_column, ensure_timestamp_webui_column, IncompatibleSchemaError
            check_webui_column_types(_session_db)
            ensure_webui_columns(_session_db)
            ensure_original_content_webui_column(_session_db)
            ensure_timestamp_webui_column(_session_db)
        except IncompatibleSchemaError:
            raise
        except Exception:
            logger.warning("Failed to open state.db — falling back to JSON storage",
                           exc_info=True)
            return None
    return _session_db


def _close_session_db():
    """Close the shared SessionDB connection. Idempotent and shutdown-safe.

    Designed to be safe to call from:
      - Normal request paths (server shutdown, test fixture teardown)
      - atexit handlers (sys.meta_path still alive)
      - pytest fixture finalizers (sys.meta_path still alive)
      - The SDK's internal __del__ path (sys.meta_path may be None —
        failures swallowed by BaseException)

    The trailing gc.collect() is load-bearing: it forces the SDK's
    SessionDB instance and its internal sqlite3.Connection objects to
    run __del__ NOW, while sys.meta_path is still populated. Without
    it, the SDK's __del__ may sit on the cyclic-GC list and only be
    collected during interpreter shutdown — exactly when sys.meta_path
    is None, which is when

        "read-conn close failed for ... : sys.meta_path is None,
         Python is likely shutting down"

    gets emitted by the hermes-agent SDK's finalizer. Forcing a GC
    pass here makes the finalizer run while sys.meta_path is still
    alive, so the SDK's close path can import sqlite3 normally and
    the warning never fires.
    """
    global _session_db
    with _session_db_lock:
        if _session_db is not None:
            try:
                _session_db.close()
            except BaseException:
                # Closing the SDK SessionDB may raise from inside its
                # close() (e.g. the SDK tries to print a warning while
                # sys.meta_path is being cleared). Swallow ALL — the
                # whole point of this function is to suppress that
                # kind of late-shutdown noise.
                pass
            _session_db = None
    # Force immediate reclamation of the SDK's internal sqlite3
    # connections while sys.meta_path is still alive. This runs ONCE
    # per shutdown — not on any request hot path. The hot path uses
    # _get_session_db(), which never reaches here.
    try:
        import gc as _gc_close_db
        _gc_close_db.collect()
    except BaseException:
        pass


def _upsert_webui_col(db, rowid, sid, col_name, value):
    """Idempotently write a __webui column to the messages table.

    If the column already has a non-NULL value for this row, skip the
    UPDATE and print a log line for debugging.  Otherwise UPDATE the
    single row identified by *rowid*.
    """
    try:
        existing = db._conn.execute(
            f"SELECT {col_name} FROM messages WHERE rowid = ?", (rowid,)
        ).fetchone()
    except Exception:
        return  # column may not exist yet
    if existing and existing[0] is not None:
        logger.debug(
            f"[webui:backfill:skip] {col_name} already set "
            f"sid={sid} rowid={rowid} existing={existing[0]!r} new={value!r}"
        )
        return
    try:
        db._conn.execute(
            f"UPDATE messages SET {col_name} = ? WHERE rowid = ?",
            (value, rowid),
        )
    except Exception:
        pass  # non-fatal


class Session:
    def __init__(self, session_id: str=None, title: str='Untitled',
                 workspace=str(DEFAULT_WORKSPACE), model=DEFAULT_MODEL,
                 messages=None, created_at=None, updated_at=None,
                 tool_calls=None, pinned: bool=False, archived: bool=False,
                 project_id: str=None, profile=None,
                 input_tokens: int=0, output_tokens: int=0, estimated_cost=None,
                 personality=None,
                 pending_user_message: str=None,
                 pending_attachments=None,
                 pending_started_at=None,
                 compression_anchor_visible_idx=None,
                 compression_anchor_message_key=None,
                 skills=None,
                 last_seen_msg_count=None,
                 mode: str='manual',
                 reasoning_effort: str=None,
                 service_tier: str=None,
                 parent_session_id: str=None,
                 compression_segment_count: int=0,
                 context_length: int=0,
                 last_prompt_tokens: int=0,
                 threshold_tokens: int=0,
                 last_compression_time: float=0,
                 lineage_root_id: str=None,
                 lineage_tip_id: str=None,
                 **kwargs):
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.title = title
        self.workspace = str(Path(workspace).expanduser().resolve()) if workspace else ''
        self.model = model
        # True when state.db has no model__webui value for this session: the
        # WebUI never recorded which model the user picked (or the row predates
        # model__webui).  Chat start refuses such sessions instead of guessing
        # a route from the SDK-owned bare model column (issue #55).
        self.model_invalid = False
        self.messages = messages or []
        self.tool_calls = tool_calls or []
        self.created_at = created_at or time.time()
        self.updated_at = updated_at or time.time()
        self.pinned = bool(pinned)
        self.archived = bool(archived)
        self.project_id = project_id or None
        self.profile = profile
        self.input_tokens = input_tokens or 0
        self.output_tokens = output_tokens or 0
        self.estimated_cost = estimated_cost
        self.personality = personality
        self.skills = skills if isinstance(skills, list) else None
        self.pending_user_message = pending_user_message
        self.pending_attachments = pending_attachments or []
        self.pending_started_at = pending_started_at
        self.compression_anchor_visible_idx = compression_anchor_visible_idx
        self.compression_anchor_message_key = compression_anchor_message_key
        self.last_seen_msg_count = last_seen_msg_count  # None = never explicitly seen
        self._mode = mode if mode in ('manual', 'smart', 'yolo') else 'manual'
        self.reasoning_effort = reasoning_effort  # None = use global config.yaml default
        self.service_tier = service_tier  # None = normal, "priority" = fast mode enabled
        self._metadata_message_count = None
        # state.db watermark stamped when a delegated child session is cached
        # (parent_session_id set). get_session() compares it on every read; a
        # mismatch means the child process wrote something and the cached copy
        # must be reloaded. Runtime-only: copy_from() does not carry it, so
        # in-place refreshes must stamp it explicitly.
        self._db_version = None
        # Compression lineage (v1 — WebUI-native sessions only)
        self.parent_session_id = parent_session_id
        self.compression_segment_count = compression_segment_count or 0
        self.context_length = context_length or 0
        self.last_prompt_tokens = last_prompt_tokens or 0
        self.threshold_tokens = threshold_tokens or 0
        self.last_compression_time = last_compression_time or 0
        self.lineage_root_id = lineage_root_id
        self.lineage_tip_id = lineage_tip_id
        # Per-session 主循环（类似 CLI 的 process_loop）
        self._process_loop_thread = None
        self._process_loop_stop = threading.Event()
        self._process_loop_last_active = time.time()
        self._pending_input = queue.Queue()  # 统一队列：用户输入 + 完成事件
        # Store any extra fields (e.g. session_approved, llm_title_generated) so
        # they survive a round-trip through save() → JSON → load().
        self.__dict__.update(kwargs)

    # ── Read watermark ──────────────────────────────────────────────────

    def mark_seen(self, msg_count: int) -> None:
        """Advance the read watermark; never move it backwards."""
        current = int(self.last_seen_msg_count or 0)
        self.last_seen_msg_count = max(current, int(msg_count))

    # ── copy_from / clone ────────────────────────────────────────────────

    def copy_from(self, other: 'Session') -> None:
        """Update data fields from another Session in-place.

        Preserves runtime fields (session_id, process loop, pending state)
        that are managed by the streaming/threading infrastructure.
        All holders of this Session reference automatically see the updated data.
        """
        self.title = other.title
        self.workspace = getattr(other, 'workspace', None)
        self.model = other.model
        self.model_invalid = bool(getattr(other, 'model_invalid', False))
        self.messages = list(other.messages)       # copy content, not reference
        self.tool_calls = list(other.tool_calls)
        self.created_at = other.created_at
        self.updated_at = other.updated_at
        self.pinned = other.pinned
        self.archived = other.archived
        self.project_id = other.project_id
        self.profile = other.profile
        self.input_tokens = other.input_tokens
        self.output_tokens = other.output_tokens
        self.estimated_cost = other.estimated_cost
        self.personality = other.personality
        self.skills = other.skills
        self.last_seen_msg_count = other.last_seen_msg_count
        self._mode = other._mode
        self.reasoning_effort = other.reasoning_effort
        self.service_tier = other.service_tier
        self._metadata_message_count = other._metadata_message_count
        self.parent_session_id = other.parent_session_id
        self.compression_segment_count = other.compression_segment_count
        self.context_length = other.context_length
        self.last_prompt_tokens = other.last_prompt_tokens
        self.threshold_tokens = other.threshold_tokens
        self.last_compression_time = other.last_compression_time
        self.lineage_root_id = other.lineage_root_id
        self.lineage_tip_id = other.lineage_tip_id
        self.compression_anchor_visible_idx = other.compression_anchor_visible_idx
        self.compression_anchor_message_key = other.compression_anchor_message_key
        # Preserve runtime fields: session_id, pending_*, _process_loop_*, _pending_input

    def clone(self) -> 'Session':
        """Return a frozen snapshot for read-only use (notify, compact, etc.).

        The snapshot has no runtime state (no process loop, no pending input).
        Mutable fields (messages, tool_calls) are deep-copied so the snapshot
        is immune to subsequent mutations on the original.
        """
        snapshot = Session.__new__(Session)
        snapshot.session_id = self.session_id
        snapshot.title = self.title
        snapshot.workspace = getattr(self, 'workspace', None)
        snapshot.model = getattr(self, 'model', None)
        snapshot.model_invalid = getattr(self, 'model_invalid', False)
        snapshot.messages = list(self.messages)
        snapshot.tool_calls = list(self.tool_calls)
        snapshot.created_at = getattr(self, 'created_at', 0)
        snapshot.updated_at = getattr(self, 'updated_at', 0)
        snapshot.pinned = getattr(self, 'pinned', False)
        snapshot.archived = getattr(self, 'archived', False)
        snapshot.project_id = getattr(self, 'project_id', None)
        snapshot.profile = getattr(self, 'profile', None)
        snapshot.input_tokens = getattr(self, 'input_tokens', 0)
        snapshot.output_tokens = getattr(self, 'output_tokens', 0)
        snapshot.estimated_cost = getattr(self, 'estimated_cost', 0.0)
        snapshot.personality = getattr(self, 'personality', None)
        snapshot.skills = getattr(self, 'skills', None)
        snapshot.last_seen_msg_count = getattr(self, 'last_seen_msg_count', None)
        snapshot._mode = getattr(self, '_mode', None)
        snapshot.reasoning_effort = getattr(self, 'reasoning_effort', None)
        snapshot.service_tier = getattr(self, 'service_tier', None)
        snapshot._metadata_message_count = getattr(self, '_metadata_message_count', None)
        snapshot.parent_session_id = getattr(self, 'parent_session_id', None)
        snapshot.compression_segment_count = getattr(self, 'compression_segment_count', 0)
        snapshot.context_length = getattr(self, 'context_length', None)
        snapshot.last_prompt_tokens = getattr(self, 'last_prompt_tokens', None)
        snapshot.threshold_tokens = getattr(self, 'threshold_tokens', None)
        snapshot.last_compression_time = getattr(self, 'last_compression_time', None)
        snapshot.lineage_root_id = getattr(self, 'lineage_root_id', None)
        snapshot.lineage_tip_id = getattr(self, 'lineage_tip_id', None)
        snapshot.compression_anchor_visible_idx = getattr(self, 'compression_anchor_visible_idx', None)
        snapshot.compression_anchor_message_key = getattr(self, 'compression_anchor_message_key', None)
        # Runtime fields: empty sentinel (snapshot has no live state)
        snapshot.pending_user_message = None
        snapshot.pending_attachments = []
        snapshot.pending_started_at = None
        snapshot._process_loop_thread = None
        snapshot._process_loop_stop = threading.Event()
        snapshot._process_loop_last_active = 0
        snapshot._pending_input = queue.Queue()
        # Preserve extra kwargs (session_approved, llm_title_generated, etc.)
        snapshot.__dict__.update({
            k: v for k, v in self.__dict__.items()
            if k not in snapshot.__dict__
        })
        return snapshot

    @staticmethod
    def _normalize_model(model: str, *, catalog: dict | None = None) -> str:
        """Normalize a model value to the ``@provider:model`` identity.

        The picker now emits ``@provider:model`` for every provider.  Bare
        ids and namespaced ``provider/model`` values (config.yaml defaults,
        CLI imports) are mapped onto a catalog entry when the provider is
        unambiguous; the result is not guaranteed to be valid — callers
        still run ``_is_valid_model_identity``.

        Args:
            catalog: pre-fetched model catalog for batch callers (GET
                /api/sessions passes one peek result for all rows so each
                row doesn't pay its own peek during a cold build, issue #16).
        """
        if not model:
            return model
        try:
            from app.api.config import normalize_model_prefix
            return normalize_model_prefix(model, catalog=catalog)
        except Exception:
            return model

    @staticmethod
    def _is_valid_model_identity(model: str | None) -> bool:
        """Return True when *model* is a routable ``@provider:model`` id.

        ``@provider:model`` is the only identity the WebUI persists in
        ``model__webui`` and accepts at chat start.  A bare id (or
        ``unknown``) has no provider hint, and a namespaced
        ``provider/model`` value is just a model id that happens to contain
        a slash — neither names the provider that should receive the
        request.  The SDK strips the prefix before a turn, so config.yaml
        then routes such values to its default endpoint, which is how issue
        #55 sent a DeepSeek model to OpenRouter.  The retired
        ``@custom:<name>:model`` form is rejected too — named custom
        providers are identified by their name slug (``@ollama1:model``).
        """
        value = str(model or "").strip()
        if not value or value.lower() == "unknown":
            return False
        if not value.startswith("@") or ":" not in value:
            return False
        provider, bare = value[1:].split(":", 1)
        if not (
            bool(provider.strip())
            and "/" not in provider
            and bool(bare.strip())
        ):
            return False
        # The retired @custom:<name>:model form names a configured custom
        # provider in its middle segment.  Reject it instead of routing it
        # through the unnamed-custom pseudo-provider.
        return not _cfg.is_legacy_custom_identity(value[1:])

    @property
    def mode(self) -> str:
        return getattr(self, '_mode', 'manual')

    @mode.setter
    def mode(self, value: str):
        if value not in ('manual', 'smart', 'yolo'):
            raise ValueError(f"Invalid mode: {value}")
        self._mode = value

    @property
    def path(self):
        return SESSION_DIR / f'{self.session_id}.json'

    def sync_webui_metadata(self, touch_updated_at: bool = True, skip_index: bool = False,
             sync_db: bool = True) -> None:
        """Persist session metadata to state.db.

        Only webui-specific columns (``__webui`` suffix) and
        ``original_content__webui`` are written.  Message content, role,
        tool_calls, tokens, and other SDK-managed fields are left untouched.
        """
        if touch_updated_at:
            self.updated_at = time.time()

        # ── Sync webui metadata to state.db ───────────────────────────────
        db = _get_session_db()
        if db is not None:
            try:
                self._sync_to_db(db)
            except Exception:
                logger.warning("state.db sync failed for %s", self.session_id,
                               exc_info=True)

        # ── Update sidebar index ────────────────────────────────────────
        if not skip_index:
            _write_session_index(updates=[self])

    # ── Internal sync helpers ─────────────────────────────────────────

    def _sync_to_db(self, db) -> None:
        """Sync webui-specific metadata to state.db.

        Pre-condition: the session row must already exist in state.db.
        For sessions created through chat turns, the SDK creates the row
        (source='cli' or source='webui' depending on the channel). For
        sessions constructed in-memory by webui (e.g. new_session), the
        caller must explicitly call db.create_session first. Callers that
        reach _sync_to_db knowing the row was created upstream (e.g.
        import_cli_session, which asserts the CLI SDK created it during
        the chat turn) do not need to create_session themselves.

        _sync_to_db deliberately does NOT call db.create_session itself:
        webui-owned metadata writes must only touch __webui columns;
        the SDK owns row creation. Calling _sync_to_db on a non-existent
        row would silently no-op the UPDATE (matches 0 rows) and leave
        the caller in an inconsistent state.

        Only updates webui-owned columns (``__webui`` suffix,
        ``original_content__webui``).  Non-webui fields (content, role,
        tool_calls, tokens, model, cwd, message_count,
        ``last_activity_at``, etc.) are managed by the hermes-agent SDK
        and are never touched here.  The user's model selection is stored
        in ``model__webui`` — the SDK-owned ``model`` column only holds
        the bare agent.model and loses the ``@provider:`` identity.

        Messages are NOT written by this method — normal turns are
        persisted by the SDK's ``append_message`` inside
        ``run_conversation``.  Operations that need to mutate the message
        list (/retry, /undo, /compress) call the SDK method
        ``replace_messages`` directly.

        The sole exception to the webui-no-message-writes rule is
        ``cancel_stream`` in ``api/streaming.py``, which may append a
        ``_partial`` assistant message (when the user cancelled
        mid-stream) and always appends a ``*Task cancelled.*``
        marker, both via ``_db.append_message``.  This maintains the
        user/assistant role alternation invariant so the SDK's
        ``repair_message_sequence`` does not merge consecutive users
        and break ``_persist_user_message_idx`` tracking, and lets
        the model see the partial content as prior context on the
        next turn.  Every other message-row write is owned by the SDK.
        """
        sid = self.session_id

        # WebUI-owned model identity.  NULL means "no valid selection": the
        # SDK-owned ``model`` column only carries a bare id and must not be
        # used to reconstruct the user's provider choice (issue #55).
        _webui_model = None
        if not getattr(self, 'model_invalid', False):
            _stored_model = str(self.model or '').strip()
            if self._is_valid_model_identity(_stored_model):
                _webui_model = _stored_model

        def _do_write(conn):
            # Ensure llm_title_generated__webui column exists (added post-migration)
            try:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN llm_title_generated__webui INTEGER DEFAULT 0"
                )
            except Exception:
                pass  # column already exists
            conn.execute(
                """UPDATE sessions SET
                   model__webui = ?,
                   pinned__webui = ?,
                   archived__webui = ?,
                   project_id__webui = ?,
                   profile__webui = ?,
                   personality__webui = ?,
                   reasoning_effort__webui = ?,
                   service_tier__webui = ?,
                   skills__webui = ?,
                   mode__webui = ?,
                   compression_anchor_visible_idx__webui = ?,
                   compression_anchor_message_key__webui = ?,
                   last_seen_msg_count__webui = ?,
                   last_compression_time__webui = ?,
                   session_approved__webui = ?,
                   lineage_root_id__webui = ?,
                   lineage_tip_id__webui = ?,
                   compression_segment_count__webui = ?,
                   context_length__webui = ?,
                   last_prompt_tokens__webui = ?,
                   threshold_tokens__webui = ?,
                   auto_compress_disabled__webui = ?,
                   auto_compress_fail_count__webui = ?,
                   llm_title_generated__webui = ?
                   WHERE id = ?""",
                (
                    _webui_model,
                    int(bool(self.pinned)),
                    int(bool(self.archived)),
                    self.project_id,
                    self.profile,
                    self.personality,
                    getattr(self, 'reasoning_effort', None),
                    getattr(self, 'service_tier', None),
                    json.dumps(self.skills) if self.skills else None,
                    getattr(self, '_mode', 'manual'),
                    self.compression_anchor_visible_idx,
                    json.dumps(self.compression_anchor_message_key) if self.compression_anchor_message_key else None,
                    self.last_seen_msg_count,
                    self.last_compression_time or None,
                    json.dumps(getattr(self, 'session_approved', None))
                        if getattr(self, 'session_approved', None) else None,
                    getattr(self, 'lineage_root_id', None),
                    getattr(self, 'lineage_tip_id', None),
                    getattr(self, 'compression_segment_count', 0) or 0,
                    getattr(self, 'context_length', 0) or 0,
                    getattr(self, 'last_prompt_tokens', 0) or 0,
                    getattr(self, 'threshold_tokens', 0) or 0,
                    int(bool(getattr(self, 'auto_compress_disabled', False))),
                    getattr(self, 'auto_compress_fail_count', 0) or 0,
                    int(bool(getattr(self, 'llm_title_generated', False))),
                    sid,
                ),
            )

        db._execute_write(_do_write)

        # NOTE: title column is owned by the hermes-agent SDK
        # (agent.title_generator + hermes_state.set_auto_title). WebUI must
        # not write the title column directly — CLAUDE.md forbids writing
        # non-__webui columns. The SDK's maybe_auto_title() fires on every
        # turn completion and writes a derived title, then upgrades it to an
        # LLM-generated title via background thread.

        # ── Backfill __webui columns ──────────────────────────────────
        # The SDK's append_message does not write webui-only columns.
        # Match each in-memory message to its DB row by identity where
        # possible: DB-loaded messages carry their row ``id``, and agent-result
        # messages carry the durable ``timestamp`` the SDK persisted.  Pure
        # positional matching is only safe when both lists have the same
        # length.  A sanitized agent history (consecutive user rows merged,
        # orphaned tool rows dropped) is shorter than the DB transcript, and
        # matching by index would then write every later __webui value onto
        # the wrong row (issue #135).
        try:
            _rows = db._conn.execute(
                "SELECT rowid, role, timestamp FROM messages "
                "WHERE session_id = ? AND active = 1 ORDER BY id",
                (sid,),
            ).fetchall()
        except Exception:
            _rows = []
        _rowids = [_r[0] for _r in _rows]
        _rowid_set = set(_rowids)
        _rowids_by_ts = {}
        for _rowid, _role, _row_ts in _rows:
            if _row_ts is None:
                continue
            try:
                _row_ts_key = float(_row_ts)
            except (TypeError, ValueError):
                continue
            _rowids_by_ts.setdefault((_role, _row_ts_key), []).append(_rowid)
        _positional_ok = len(self.messages) == len(_rowids)
        _used_rowids = set()
        for i, _m in enumerate(self.messages):
            if not isinstance(_m, dict):
                continue
            _rowid = None
            _msg_id = _m.get("id")
            if (isinstance(_msg_id, int) and _msg_id in _rowid_set
                    and _msg_id not in _used_rowids):
                _rowid = _msg_id
            _msg_ts = _m.get("timestamp")
            if _rowid is None and _msg_ts is not None:
                try:
                    _msg_ts_key = float(_msg_ts)
                except (TypeError, ValueError):
                    _msg_ts_key = None
                if _msg_ts_key is not None:
                    _candidates = [
                        _r for _r in _rowids_by_ts.get(
                            (_m.get("role"), _msg_ts_key), (),
                        )
                        if _r not in _used_rowids
                    ]
                    if len(_candidates) == 1:
                        _rowid = _candidates[0]
            if (_rowid is None and _positional_ok
                    and i < len(_rowids) and _rowids[i] not in _used_rowids):
                _rowid = _rowids[i]
            if _rowid is None:
                continue
            _used_rowids.add(_rowid)

            # original_content__webui
            _oc = _m.get("original_content__webui")
            if _oc and _m.get("role") == "user":
                _upsert_webui_col(db, _rowid, sid, "original_content__webui", _oc)

            # timestamp__webui
            _ts = _m.get("timestamp__webui")
            if _ts is not None:
                _upsert_webui_col(db, _rowid, sid, "timestamp__webui", _ts)

    # ── DB column → Session field mapping ──────────────────────────────
    # Columns that map directly (same name in both)
    _DB_DIRECT_FIELDS = (
        'title', 'model', 'pinned__webui', 'archived__webui', 'project_id__webui', 'profile__webui',
        'input_tokens', 'output_tokens', 'personality__webui', 'reasoning_effort__webui',
        'service_tier__webui', 'skills__webui', 'mode__webui', 'parent_session_id',
        'compression_segment_count__webui', 'compression_anchor_visible_idx__webui',
        'compression_anchor_message_key__webui', 'last_seen_msg_count__webui',
        'last_compression_time__webui', 'lineage_root_id__webui', 'lineage_tip_id__webui',
        'context_length__webui', 'last_prompt_tokens__webui', 'threshold_tokens__webui',
        'auto_compress_disabled__webui', 'auto_compress_fail_count__webui',
        'llm_title_generated__webui',
    )
    # Columns that need name mapping or type conversion
    _DB_MAPPED_FIELDS = {
        'id': 'session_id',
        'cwd': 'workspace',
        'started_at': 'created_at',
        'last_activity_at': 'updated_at',
        'estimated_cost_usd': 'estimated_cost',
    }

    @classmethod
    def _from_db_row(cls, row: dict, messages: list = None):
        """Build a Session from a state.db sessions table row + message list.

        ``row`` is a dict from ``SessionDB.get_session()``.
        ``messages`` is a list of message dicts from ``SessionDB.get_messages()``.
        """
        kwargs = {}

        # Helper to strip __webui suffix from DB column names → Python attr names
        def _attr_name(db_col: str) -> str:
            return db_col.replace("__webui", "")

        # Direct-mapped fields
        for field in cls._DB_DIRECT_FIELDS:
            if field in row and row[field] is not None:
                kwargs[_attr_name(field)] = row[field]

        # Name-mapped fields
        for db_col, session_attr in cls._DB_MAPPED_FIELDS.items():
            if db_col in row and row[db_col] is not None:
                kwargs[session_attr] = row[db_col]
            elif db_col in row and row[db_col] is None and session_attr == 'workspace':
                # cwd can be NULL in state.db — pass empty string so Session
                # does not fall back to DEFAULT_WORKSPACE
                kwargs[session_attr] = ''
            elif db_col == 'last_activity_at' and row.get('last_activity_at') is None:
                # last_activity_at is NULL for sessions that have never had a
                # message appended through the SDK (e.g. freshly imported CLI
                # sessions before the SDK bumps it on the next append). Falling
                # back to time.time() in Session.__init__ (the default for a
                # missing updated_at kwarg) would make a Session.load() reload
                # of a freshly-imported gateway session sort above newer webui
                # sessions in the sidebar. Mirror _all_sessions_from_db's
                # `last_activity_at or started_at` projection so the in-memory
                # view matches what the DB read returns.
                _started = row.get('started_at')
                if _started is not None:
                    kwargs['updated_at'] = _started

        # Deserialize JSON columns
        for col in ('skills__webui', 'session_approved__webui', 'compression_anchor_message_key__webui'):
            val = row.get(col)
            if isinstance(val, str) and val:
                try:
                    kwargs[_attr_name(col)] = json.loads(val)
                except (json.JSONDecodeError, TypeError):
                    kwargs[_attr_name(col)] = None
            elif val is not None:
                kwargs[_attr_name(col)] = val

        # Boolean columns stored as INTEGER
        for col in ('pinned__webui', 'archived__webui', 'auto_compress_disabled__webui', 'llm_title_generated__webui'):
            _attr = col.replace("__webui", "")
            if _attr in kwargs:
                kwargs[_attr] = bool(kwargs[_attr])

        # ── WebUI model identity (issue #55) ──────────────────────────────
        # The ``model`` column is SDK-owned and holds the bare agent.model the
        # agent wrote after a turn — the ``@provider:`` prefix the user picked
        # is gone.  ``model__webui`` is written by _sync_to_db and is the only
        # authoritative record of that selection.  When it is NULL the
        # session's model identity is unknown; never reconstruct it from the
        # SDK billing/model columns — mark the session invalid so chat start
        # asks the user to pick a model again.  Values without an @provider:
        # identity (bare ids, namespaced ``provider/model`` values,
        # ``unknown``, malformed ``@`` forms) are invalid too: they cannot
        # be routed once the SDK strips the prefix.
        _webui_model = str(row.get('model__webui') or '').strip()
        if cls._is_valid_model_identity(_webui_model):
            kwargs['model'] = _webui_model
            kwargs['model_invalid'] = False
        else:
            kwargs['model_invalid'] = True

        # Carry through any extra DB columns as kwargs so they survive
        # round-trips (e.g. llm_title_generated, session_approved already handled above)
        known = set(cls._DB_DIRECT_FIELDS) | set(cls._DB_MAPPED_FIELDS.keys())
        known.add('model__webui')
        # Also block bare columns that have a __webui counterpart — the
        # __webui value was already mapped above and the bare value (always
        # 0 from the SDK schema) must not overwrite it.
        for field in cls._DB_DIRECT_FIELDS:
            if field.endswith('__webui'):
                known.add(field.replace('__webui', ''))
        for k, v in row.items():
            if k not in known and v is not None and not k.startswith('_'):
                kwargs[k] = v

        kwargs['messages'] = messages or []
        # Gateway/CLI sessions are read-only (except subagent sessions).
        # Use parent_session_id (not source) to detect subagent sessions —
        # webui-created subagents inherit HERMES_SESSION_SOURCE=webui from
        # the parent process, so their DB source is 'webui', not 'subagent'.
        source = row.get('source')
        _parent = row.get('parent_session_id')
        if _parent:
            kwargs['_readonly'] = False
            kwargs['is_subagent_session'] = True
            kwargs['source_tag'] = source or 'subagent'
        elif source and source != 'webui':
            kwargs['_readonly'] = True
            kwargs['is_cli_session'] = True
            kwargs['source_tag'] = source
            if not kwargs.get('workspace'):
                # Mirror get_cli_sessions() and SessionWatcher so reloading a
                # gateway/A2A session with cwd NULL never pushes workspace=''
                # and moves the sidebar item into "No Workspace".
                kwargs['workspace'] = _resolve_gateway_workspace()
        # Normalize: strip empty tool_calls (JSON "[]" stored in DB)
        # and convert None→absent. LLM APIs reject empty tool_calls arrays.
        for _m in kwargs['messages']:
            if isinstance(_m, dict):
                _tc = _m.get('tool_calls')
                if _tc is None or (isinstance(_tc, list) and not _tc):
                    _m.pop('tool_calls', None)
        kwargs['tool_calls'] = []
        return cls(**kwargs)

    @classmethod
    def load(cls, sid):
        """Load a full session (metadata + messages) from state.db."""
        if not sid or not all(c in '0123456789abcdefghijklmnopqrstuvwxyz_' for c in sid):
            return None
        db = _get_session_db()
        if db is None:
            return cls._load_json_fallback(sid)
        try:
            row = db.get_session(sid)
        except Exception:
            logger.debug("state.db read failed for %s — falling back to JSON", sid)
            return cls._load_json_fallback(sid)
        if row is None:
            return cls._load_json_fallback(sid)
        try:
            messages = db.get_messages(sid, include_inactive=True)
        except Exception:
            messages = []
        # ── Display-layer reasoning dedup ──────────────────────────
        # The SDK may echo identical reasoning onto multiple assistant messages
        # within a turn (DeepSeek provider echo).  Only strip the reasoning from
        # a content-empty assistant when the NEXT assistant carries the SAME
        # reasoning string — otherwise the reasoning is legitimate (e.g. the
        # thinking that led to tool calls before any text was emitted) and must
        # be preserved.  Mirrors the frontend dedup in ChatMessages.tsx.
        for i, _m in enumerate(messages):
            if not (isinstance(_m, dict) and _m.get('role') == 'assistant' and _m.get('reasoning')):
                continue
            _ct = _m.get('content', '')
            if _ct and not (isinstance(_ct, str) and not _ct.strip()):
                continue  # has visible text — keep reasoning
            # Content empty: strip only if the next assistant echoes the same reasoning.
            for _n in messages[i + 1:]:
                if isinstance(_n, dict) and _n.get('role') == 'assistant':
                    if _n.get('reasoning') == _m.get('reasoning'):
                        _m['reasoning'] = ''
                    break
        return cls._from_db_row(row, messages)

    @classmethod
    def _load_json_fallback(cls, sid):
        """Fallback: load session from JSON file (used when state.db unavailable)."""
        p = SESSION_DIR / f'{sid}.json'
        if not p.exists():
            return None
        return cls(**json.loads(p.read_text(encoding='utf-8')))

    @classmethod
    def load_metadata_only(cls, sid):
        """Load session metadata from state.db without messages.

        Used for fast sidebar switching — avoids loading the full message
        array.  Falls back to JSON when state.db is unavailable.
        """
        if not sid or not all(c in '0123456789abcdefghijklmnopqrstuvwxyz_' for c in sid):
            return None
        db = _get_session_db()
        if db is None:
            return cls._load_json_metadata_fallback(sid)
        try:
            row = db.get_session(sid)
        except Exception:
            logger.debug("state.db metadata read failed for %s", sid)
            return cls._load_json_metadata_fallback(sid)
        if row is None:
            return cls._load_json_metadata_fallback(sid)
        session = cls._from_db_row(row, [])
        # message_count from DB is authoritative; use it for the metadata hint
        msg_count = row.get('message_count')
        if isinstance(msg_count, int) and msg_count >= 0:
            session._metadata_message_count = msg_count
        return session

    @classmethod
    def _load_json_metadata_fallback(cls, sid):
        """Fallback: load metadata from JSON prefix (used when state.db unavailable)."""
        p = SESSION_DIR / f'{sid}.json'
        if not p.exists():
            return None
        try:
            prefix = _read_metadata_json_prefix(p)
            if not prefix:
                return cls.load(sid)
            parsed = json.loads(prefix)
            needed = {'session_id', 'title', 'created_at', 'updated_at'}
            if not needed.issubset(parsed.keys()):
                return cls.load(sid)
            parsed['messages'] = []
            parsed['tool_calls'] = []
            session = cls(**parsed)
            session._metadata_message_count = _lookup_index_message_count(sid)
            return session
        except Exception:
            return cls.load(sid)

    def compact(self, include_runtime=False, active_session_ids=None, active_stream_id=None) -> dict:
        active_session_ids = active_session_ids if active_session_ids is not None else set()
        # Clamp last_seen_msg_count: it should never exceed message_count.
        # When last_seen > message_count, it means history was cleared or
        # compressed. Clamp to message_count (= "seen all current messages").
        # The actual data-level fix happens in _fix_stale_last_seen_msg_count()
        # called when loading a session for viewing.
        _msg_count = (
            self._metadata_message_count
            if self._metadata_message_count is not None
            else len(self.messages)
        )
        _clamped_last_seen = min(int(self.last_seen_msg_count or 0), _msg_count)
        return {
            'session_id': self.session_id,
            'title': self.title,
            'workspace': self.workspace,
            'model': self.model,
            'model_invalid': bool(getattr(self, 'model_invalid', False)),
            'message_count': _msg_count,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
            'last_activity_at': self.updated_at,
            'pinned': self.pinned,
            'archived': self.archived,
            'project_id': self.project_id,
            'profile': self.profile,
            'input_tokens': self.input_tokens,
            'output_tokens': self.output_tokens,
            'estimated_cost': self.estimated_cost,
            'personality': self.personality,
            'reasoning_effort': getattr(self, 'reasoning_effort', None),
            'service_tier': getattr(self, 'service_tier', None),
            'skills': self.skills,
            'last_seen_msg_count': _clamped_last_seen,
            'compression_anchor_visible_idx': self.compression_anchor_visible_idx,
            'compression_anchor_message_key': self.compression_anchor_message_key,
            'mode': getattr(self, 'mode', 'manual'),
            '_parent_session_id': getattr(self, 'parent_session_id', None),
            '_compression_segment_count': getattr(self, 'compression_segment_count', 0) or 0,
            '_lineage_root_id': getattr(self, 'lineage_root_id', None),
            '_lineage_tip_id': getattr(self, 'lineage_tip_id', None),
            'context_length': getattr(self, 'context_length', 0) or 0,
            'last_prompt_tokens': getattr(self, 'last_prompt_tokens', 0) or 0,
            'threshold_tokens': getattr(self, 'threshold_tokens', 0) or 0,
            'last_compression_time': getattr(self, 'last_compression_time', 0) or 0,
            'active_stream_id': active_stream_id,
            'is_streaming': _is_streaming_session(
                self.session_id, active_session_ids
            ) if include_runtime else False,
            # Gateway/CLI session markers (set by _from_db_row for non-webui sessions)
            '_readonly': getattr(self, '_readonly', None),
            'is_cli_session': getattr(self, 'is_cli_session', None),
            'is_subagent_session': getattr(self, 'is_subagent_session', None) or getattr(self, 'parent_session_id', None) is not None,
            'source_tag': getattr(self, 'source_tag', None),
            'auto_compress_disabled': getattr(self, 'auto_compress_disabled', False),
            '_has_process_loop': getattr(self, '_process_loop_thread', None) is not None and self._process_loop_thread.is_alive(),
            # Delegate children info (computed by _update_parent_delegate_count)
            '_has_delegate_children': getattr(self, '_has_delegate_children', False),
            '_delegate_children_count': getattr(self, '_delegate_children_count', 0),
            '_delegate_running_count': getattr(self, '_delegate_running_count', 0),
        }

# ── Delegated-child cache watermark ────────────────────────────────────────
# A delegated subagent session (sessions.parent_session_id != NULL) is written
# to state.db by the child agent process, not by this WebUI process. The cached
# Session object is never updated as the child works, so serving it blindly
# froze the transcript at first-load time and made the newest tool call vanish
# from the session view after a refresh (issue #130). Each read compares a
# cheap state.db watermark with the one stamped when the object was loaded and
# reloads only when the child has written something.

# Sentinel: the state.db watermark itself could not be read.
_DB_VERSION_UNAVAILABLE = object()

_DELEGATED_DB_VERSION_SQL = (
    "SELECT COALESCE(s.message_count, 0), s.ended_at, "
    "COALESCE(s.rewind_count, 0), "
    "COALESCE((SELECT MAX(m.id) FROM messages m "
    "          WHERE m.session_id = s.id), 0) "
    "FROM sessions s WHERE s.id = ?"
)


def _is_delegated_session(session):
    """True for a delegated child session (placeholder or persisted)."""
    return getattr(session, 'parent_session_id', None) is not None


def _read_delegated_db_version(db, sid):
    """Return the state.db watermark for *sid*, or None when the row is gone."""
    with db._read_ctx() as conn:
        row = conn.execute(_DELEGATED_DB_VERSION_SQL, (sid,)).fetchone()
    if row is None:
        return None
    return (int(row[0] or 0), row[1], int(row[2] or 0), int(row[3] or 0))


def _delegated_db_version_from_session(session):
    """Build the same watermark from an already-loaded Session.

    Must be derived from the loaded object (its row kwargs and message ids),
    never from a fresh DB query after the load: a child write racing the load
    would otherwise be stamped into the baseline and the cached transcript
    would miss it forever.
    """
    if not hasattr(session, 'message_count'):
        return None
    max_id = 0
    for m in getattr(session, 'messages', None) or []:
        if isinstance(m, dict):
            try:
                mid = int(m.get('id') or 0)
            except (TypeError, ValueError):
                mid = 0
            if mid > max_id:
                max_id = mid
    return (
        int(getattr(session, 'message_count', 0) or 0),
        getattr(session, 'ended_at', None),
        int(getattr(session, 'rewind_count', 0) or 0),
        max_id,
    )


def reopen_session_if_ended(sid):
    """Clear ended_at before a new turn so the session reads as active.

    Mirrors the SDK CLI resume path (cli_agent_setup_mixin.py). Best-effort:
    a missing row or a failed write is logged and must never block the turn.
    Returns True when an ended row was reopened.
    """
    db = _get_session_db()
    if db is None:
        return False
    try:
        row = db.get_session(sid)
        if row is None or row.get('ended_at') is None:
            return False
        db.reopen_session(sid)
        with LOCK:
            cached = SESSIONS.get(sid)
            if cached is not None:
                cached.ended_at = None
        return True
    except Exception:
        logger.warning(
            "reopen_session failed for %s", sid[:12], exc_info=True
        )
        return False


def get_session(sid, metadata_only=False):
    """Load a session, optionally with metadata only (skipping the messages array).

    Metadata-only loads intentionally do not populate the full-session cache.
    Otherwise a later full load could return a compact object with an empty
    messages list. Use this when you only need compact() metadata and not the
    actual message history (e.g., for fast sidebar switching).

    WebUI-owned sessions are served from the in-process object, which carries
    runtime state (process loop, pending input) and may be ahead of state.db.
    Delegated child sessions are written by the child process; they stay cached
    while a cheap state.db watermark matches the one stamped at load time and
    are reloaded when it changes.
    """
    cached = None
    with LOCK:
        cached = SESSIONS.get(sid)
        if cached is not None:
            if getattr(cached, 'is_cli_session', None):
                # External-source sessions (gateway/CLI) are written by a
                # separate process — always reload from state.db so messages
                # and metadata are visible without a server restart.
                SESSIONS.pop(sid, None)
                cached = None
            elif not _is_delegated_session(cached):
                # WebUI-owned session: this process is the writer.
                SESSIONS.move_to_end(sid)
                return cached

    if cached is not None:
        db = _get_session_db()
        if db is None:
            db_version = _DB_VERSION_UNAVAILABLE
        else:
            try:
                db_version = _read_delegated_db_version(db, sid)
            except Exception:
                logger.debug(
                    "delegated session version read failed for %s", sid,
                    exc_info=True,
                )
                db_version = _DB_VERSION_UNAVAILABLE

        if db_version is _DB_VERSION_UNAVAILABLE:
            # state.db unreadable: fail open to the cached known-good object
            # rather than turning a transient read failure into a 404.
            with LOCK:
                current = SESSIONS.get(sid)
                if current is not None and _is_delegated_session(current):
                    SESSIONS.move_to_end(sid)
                    return current
            cached = None
        elif (
            db_version is not None
            and getattr(cached, '_db_version', None) == db_version
        ):
            with LOCK:
                current = SESSIONS.get(sid)
                if current is cached:
                    SESSIONS.move_to_end(sid)
                    return current
            cached = None
        elif db_version is None and getattr(cached, '_is_placeholder', False):
            # The child row has not been persisted yet; keep the memory stub.
            with LOCK:
                current = SESSIONS.get(sid)
                if current is cached:
                    SESSIONS.move_to_end(sid)
                    return current
            cached = None
        elif metadata_only:
            # Stale body: return fresh metadata without evicting the full
            # cached entry. A later full read reloads it.
            s = Session.load_metadata_only(sid)
            if s:
                return s
            raise KeyError(sid)
        else:
            # Body changed or the row disappeared: evict and reload.
            with LOCK:
                if SESSIONS.get(sid) is cached:
                    SESSIONS.pop(sid, None)
    if metadata_only:
        s = Session.load_metadata_only(sid)
        if s:
            return s
    else:
        s = Session.load(sid)
    if s:
        # Restore persisted session approvals into the in-memory approval set
        # so they survive server restarts.
        _saved = getattr(s, 'session_approved', None)
        if _saved and isinstance(_saved, list) and len(_saved) > 0:
            # The SDK session set is keyed by the prefixed WebUI key -- the
            # same key approve_session() writes and is_approved() reads -- so
            # restored approvals must land there too.  The installed SDK does
            # not export a restore helper; approval_state writes its real
            # ``_session_approved`` under the SDK's own lock.
            approval_state.restore_patterns(sdk_session_key(sid), _saved)
        # YOLO is process memory only (tools.approval._session_yolo) while
        # the mode is persisted in state.db.  Re-apply it at load time so a
        # restart cannot leave the UI showing YOLO while the SDK runs the
        # configured approval mode and raises approval cards.
        approval_state.apply_session_mode(sid, getattr(s, 'mode', 'manual'))
        if _is_delegated_session(s):
            # Baseline for the next read's watermark comparison. Derived from
            # this load's own row/messages so a concurrent child write cannot
            # be stamped as already-cached.
            s._db_version = _delegated_db_version_from_session(s)
        with LOCK:
            SESSIONS[sid] = s
            SESSIONS.move_to_end(sid)
            while len(SESSIONS) > SESSIONS_MAX:
                SESSIONS.popitem(last=False)  # evict least recently used
        # Compute delegate children info before notifying so the frontend
        # gets accurate _has_delegate_children / _delegate_running_count.
        _compute_delegate_info(s)
        _notify_session_event('upsert_session', s)
        return s
    raise KeyError(sid)


def _fix_stale_last_seen_msg_count(s):
    """Detect and fix sessions where last_seen_msg_count > message_count.

    This condition occurs when history was cleared (or compressed) but
    last_seen_msg_count was not reset — a bug in earlier clear-history code.
    When detected, clamp last_seen_msg_count to message_count (= "seen all
    current messages") and persist the fix to disk.
    """
    actual_msg_count = len(s.messages)
    last_seen = int(s.last_seen_msg_count or 0)
    if last_seen > actual_msg_count:
        logger.info(
            "[fix-stale-last_seen] session=%s title='%s' "
            "last_seen_msg_count=%d > actual_message_count=%d — "
            "clamping to %d (history was cleared)",
            s.session_id, s.title, last_seen, actual_msg_count,
            actual_msg_count,
        )
        s.last_seen_msg_count = actual_msg_count
        try:
            s.sync_webui_metadata(touch_updated_at=False)
        except Exception:
            logger.debug(
                "Failed to persist stale last_seen fix for session %s",
                s.session_id,
            )


def new_session(workspace=None, model=None, profile=None, defer_notify=False):
    """Create a new session with sensible defaults and persist to state.db.

    Defaults are resolved as follows (caller-supplied values take precedence):
      - workspace: the built-in Default workspace (issue #7) — there is no
        global "last workspace"; workspace ownership lives on each session
        (state.db cwd), and welcome-state/"+" sessions default to Default
      - model: configured default model, falling back to the first
        available provider model when no default is configured
      - reasoning_effort: "high"
      - personality: None (global default)
      - skills: None (all skills available)
      - session_approved: None

    The session is persisted to state.db immediately so that the composer
    footer reflects the resolved defaults, even before the first message.

    *profile* — when supplied by the caller (e.g. from the request body sent
    by the active browser tab), it is used directly so that concurrent clients
    on different profiles don't fight over a shared process-global.  If not
    supplied, we fall back to the process-level active profile.

    *defer_notify* — when True, skip the upsert_session notify.  Use this
    when the caller is about to emit a closely-related notify (e.g.
    begin_stream) so we don't pay for two notify IPCs in a row.
    """
    if profile is None:
        try:
            from app.api.profiles import get_active_profile_name
            profile = get_active_profile_name()
        except ImportError:
            profile = None
    effective_model = model or get_default_model_for_new_session()
    # Normalize bare model names to @provider:model so downstream paths
    # (drain, replay) can resolve the provider without ambiguity.
    effective_model = Session._normalize_model(effective_model)
    # Inherit default_mode from global settings for new sessions
    try:
        from app.api.config import load_settings
        default_mode = load_settings().get("default_mode", "manual")
    except Exception:
        default_mode = "manual"
    s = Session(
        workspace=workspace or str(DEFAULT_WORKSPACE),
        model=effective_model,
        profile=profile,
        mode=default_mode,
        reasoning_effort="high",
    )
    # No routable model identity (empty catalog, no default, or a bare id the
    # catalog could not attribute to a provider): mark the session invalid
    # until the user picks one.
    s.model_invalid = not Session._is_valid_model_identity(effective_model)
    with LOCK:
        SESSIONS[s.session_id] = s
        SESSIONS.move_to_end(s.session_id)
        while len(SESSIONS) > SESSIONS_MAX:
            SESSIONS.popitem(last=False)
    if not defer_notify:
        _notify_session_event('upsert_session', s)

    # Ensure row exists in state.db before sync_webui_metadata can write
    # __webui columns. _sync_to_db deliberately does not auto-create rows
    # (webui-owned metadata writes must only touch __webui columns; the
    # SDK owns row creation).
    try:
        db = _get_session_db()
        if db is not None:
            db.create_session(s.session_id, 'webui')
    except Exception:
        logger.warning("Failed to create session row %s in state.db",
                       s.session_id, exc_info=True)

    # Persist defaults to state.db immediately so the composer footer
    # reflects the selected workspace / model / reasoning / etc.
    try:
        s.sync_webui_metadata()
    except Exception:
        logger.warning("Failed to persist new session %s to state.db",
                       s.session_id, exc_info=True)

    # ── Persist cwd to state.db ──────────────────────────────────────
    # Background:
    #   The cwd column in state.db stores the session's workspace path,
    #   used by the sidebar for grouping and display.  For CLI/gateway
    #   sessions, cwd is written by the SDK's update_session_cwd() when
    #   the terminal directory changes (tui_gateway/server.py).
    #
    # Problem:
    #   WebUI sessions never go through the gateway.  sync_webui_metadata()
    #   only writes __webui columns and never touches cwd.  As a result,
    #   cwd stays NULL for all WebUI sessions, causing the sidebar to
    #   display "未分配工作区" (unassigned workspace).
    #
    # Fix:
    #   Call the SDK's SessionDB.update_session_cwd() after
    #   sync_webui_metadata() to persist the workspace to the cwd column.
    #   This is the SDK's high-level API — not a direct DB write.
    if s.workspace:
        # B.4 — cwd write runs on a daemon thread so we don't block the
        # caller on a separate IPC/SQL write.  cwd is only used by the
        # sidebar for workspace grouping, so a brief async window (a few
        # ms) is invisible to the user.  Capture locals by alias to avoid
        # late-binding the loop variable.
        _sid_for_cwd = s.session_id
        _workspace_for_cwd = s.workspace

        def _defer_cwd_write():
            try:
                db = _get_session_db()
                if db is not None:
                    db.update_session_cwd(_sid_for_cwd, _workspace_for_cwd)
            except Exception:
                logger.debug("Failed to persist cwd for new session %s",
                             _sid_for_cwd, exc_info=True)

        threading.Thread(target=_defer_cwd_write, daemon=True).start()

    return s

def _hide_from_default_sidebar(session: dict) -> bool:
    """Return True for internal/background sessions hidden from the default list."""
    sid = str(session.get('session_id') or '')
    source = session.get('source_tag') or session.get('source')
    return source == 'cron' or sid.startswith('cron_')


def _hide_empty_untitled(title, message_count, input_tokens, created_at, updated_at) -> bool:
    """Sidebar visibility predicate for #1171.

    Hide Untitled + 0-message sessions that have never had any activity
    (no input_tokens, created_at == updated_at). Applied in both the
    state.db path and the JSON-fallback path so the sidebar stays consistent
    regardless of which storage backend answered the read.

    `title` is matched via prefix because ``set_session_title`` auto-suffixes
    ``Untitled #2``, ``Untitled #3`` etc. on collisions (#1171) — those
    variants are also "untouched empty scratch-pad sessions" from the
    user's perspective and must be hidden the same way.
    """
    title_str = title or ''
    return (
        (title_str == 'Untitled' or title_str.startswith('Untitled #'))
        and (message_count or 0) == 0
        and (input_tokens or 0) == 0
        and abs((updated_at or 0) - (created_at or 0)) < 5
    )


def _append_archived_sessions(result):
    """Append archived (read-only compaction snapshots) for sessions whose
    ``archived`` flag is set, avoiding filesystem scans for all other sessions.
    """
    try:
        for s in result:
            if not s.get('archived'):
                continue
            sid = s.get('session_id', '')
            archive_dir = SESSION_DIR / f'{sid}_archived'
            if not archive_dir.is_dir():
                continue
            for p in sorted(archive_dir.glob('compaction_*.json')):
                try:
                    data = json.loads(p.read_text(encoding='utf-8'))
                    result.append({
                        'session_id': f'{sid}/{p.stem}',
                        'title': data.get('title', ''),
                        'workspace': data.get('workspace', ''),
                        'model': data.get('model'),
                        'message_count': len(data.get('messages', [])),
                        # Archived compaction snapshots are read-only history the
                        # user is not reading: treat them as fully seen so the
                        # row never looks unread to the frontend.
                        'last_seen_msg_count': len(data.get('messages', [])),
                        'created_at': data.get('created_at', 0),
                        'updated_at': data.get('updated_at', 0),
                        'archived': False,
                        'pinned': False,
                        'project_id': data.get('project_id'),
                        'profile': data.get('profile'),
                        '_parent_session_id': sid,
                        '_readonly': True,
                        '_compaction_n': data.get('_compaction_n', 0),
                    })
                except Exception:
                    logger.debug("Failed to read archived session %s", p)
    except Exception:
        pass
    return result


def all_sessions():
    """Return compact session list for the sidebar.

    Primary: query state.db via list_sessions_rich for O(1) indexed access.
    Fallback: JSON index file or directory scan when state.db is unavailable.
    """
    active_session_ids = _active_session_ids()

    # ── Primary: state.db query ────────────────────────────────────────
    db = _get_session_db()
    if db is not None:
        try:
            result = _all_sessions_from_db(db, active_session_ids)
            if result is not None:
                return result
        except Exception:
            logger.debug("state.db session list failed, falling back to JSON index")

    # ── Fallback: JSON index or directory scan ─────────────────────────
    return _all_sessions_from_json(active_session_ids)


def _all_sessions_from_db(db, active_session_ids):
    """Build session list from state.db."""
    try:
        rows = db.list_sessions_rich(source='webui', order_by_last_active=True)
    except Exception:
        return None
    if not rows:
        return []

    compact_list = []
    for row in rows:
        sid = row.get('id') or row.get('session_id')
        # WebUI-owned model identity (issue #55).  Fall back to the SDK's bare
        # ``model`` column for display only, and flag the row as invalid so
        # the composer asks the user to pick a model instead of silently
        # routing the next prompt through config.yaml's default provider.
        _webui_model = str(row.get('model__webui') or '').strip()
        _webui_model_valid = Session._is_valid_model_identity(_webui_model)
        compact = {
            'session_id': sid,
            'title': row.get('title', 'Untitled'),
            'workspace': str(Path(row['cwd']).expanduser().resolve()) if row.get('cwd') else '',
            'model': _webui_model if _webui_model_valid else row.get('model', ''),
            'model_invalid': not _webui_model_valid,
            'message_count': row.get('message_count', 0),
            'created_at': row.get('started_at', 0),
            'updated_at': row.get('last_activity_at') or row.get('started_at', 0),
            'last_activity_at': row.get('last_activity_at') or row.get('started_at', 0),
            'pinned': bool(row.get('pinned__webui', False)),
            'archived': bool(row.get('archived__webui', False)),
            'project_id': row.get('project_id'),
            'profile': row.get('profile') or 'default',
            'input_tokens': row.get('input_tokens', 0),
            'output_tokens': row.get('output_tokens', 0),
            'estimated_cost': row.get('estimated_cost_usd'),
            # WebUI columns use __webui suffix in state.db after migration
            'personality': row.get('personality__webui'),
            'reasoning_effort': row.get('reasoning_effort__webui'),
            'service_tier': row.get('service_tier__webui'),
            'skills': _deserialize_json_field(row.get('skills__webui')),
            'last_seen_msg_count': min(int(row.get('last_seen_msg_count__webui') or 0), row.get('message_count', 0) or 0),
            'compression_anchor_visible_idx': row.get('compression_anchor_visible_idx__webui'),
            'compression_anchor_message_key': row.get('compression_anchor_message_key__webui'),
            'mode': row.get('mode__webui', 'manual'),
            '_parent_session_id': row.get('parent_session_id'),
            # Mirror Session.compact() (line 924): subagent = has parent_session_id.
            # The DB `source` value is 'webui' for webui-spawned subagents (the SDK
            # inherits HERMES_SESSION_SOURCE from the parent process), so we MUST
            # derive from parent_session_id, not source_tag.
            'is_subagent_session': row.get('parent_session_id') is not None,
            '_compression_segment_count': row.get('compression_segment_count__webui', 0) or 0,
            '_lineage_root_id': row.get('lineage_root_id__webui'),
            '_lineage_tip_id': row.get('lineage_tip_id__webui'),
            'context_length': row.get('context_length__webui', 0) or 0,
            'last_prompt_tokens': row.get('last_prompt_tokens__webui', 0) or 0,
            'threshold_tokens': row.get('threshold_tokens__webui', 0) or 0,
            'last_compression_time': row.get('last_compression_time__webui', 0) or 0,
            'is_streaming': False,
        }
        compact_list.append(compact)

    # Overlay in-memory sessions (may have runtime state not yet flushed to DB).
    # The state.db title is authoritative (it goes through set_session_title
    # with a UNIQUE constraint), so preserve it over the in-memory value.
    # Subagent sessions: overlay active_stream_id so loadSessions() returns
    # a complete baseline for stream state reconciliation on reconnect.
    with LOCK:
        for s in SESSIONS.values():
            _sid = s.session_id
            _stream_id = stream_manager.get_stream_id(_sid)
            if getattr(s, 'is_subagent_session', False):
                # Subagent: only overlay active_stream_id, don't expand to full compact
                for c in compact_list:
                    if c['session_id'] == _sid:
                        c['active_stream_id'] = _stream_id
                        break
                continue
            found = False
            for c in compact_list:
                if c['session_id'] == _sid:
                    db_title = c.get('title', '')
                    c.update(s.compact(include_runtime=True,
                                       active_session_ids=active_session_ids,
                                       active_stream_id=_stream_id))
                    if db_title:
                        c['title'] = db_title
                    found = True
                    break
            if not found:
                compact_list.append(s.compact(include_runtime=True,
                                               active_session_ids=active_session_ids,
                                               active_stream_id=_stream_id))

    # Hide empty Untitled sessions (#1171) — applied AFTER the overlay so it
    # covers both DB rows and SESSIONS-only entries (e.g. a brand-new
    # session that's never been persisted).
    result = [s for s in compact_list if not _hide_empty_untitled(
        s.get('title', 'Untitled'),
        s.get('message_count', 0),
        s.get('input_tokens', 0),
        s.get('created_at', 0),
        s.get('updated_at', 0),
    )]
    result = [s for s in result if not _hide_from_default_sidebar(s)]
    # Subagent sessions live only inside the parent's delegate tree — never in
    # the primary workspace list. session_visible() (line 1611) already excludes
    # them in get_cli_sessions(); mirror that here so an older client/server
    # pair that doesn't read `is_subagent_session` from the wire cannot leak
    # them. Strict AND: drop only when BOTH the flag and the parent are present.
    result = [s for s in result
              if not (s.get('is_subagent_session') is True
                      and s.get('_parent_session_id'))]
    result = _append_archived_sessions(result)
    return result


def _deserialize_json_field(val):
    """Deserialize a JSON-encoded TEXT column, or pass through if already parsed."""
    if isinstance(val, str):
        try:
            return json.loads(val)
        except (json.JSONDecodeError, TypeError):
            return None
    return val


def _all_sessions_from_index(active_session_ids):
    """Build session list from _index.json (legacy fast path)."""
    index = json.loads(SESSION_INDEX_FILE.read_text(encoding='utf-8'))
    index = [
        s for s in index
        if _index_entry_exists(s.get('session_id'))
    ]
    backfilled = []
    for i, s in enumerate(index):
        if 'last_activity_at' not in s:
            full = Session.load(s.get('session_id'))
            if full:
                index[i] = full.compact()
                backfilled.append(full)
    if backfilled:
        try:
            _write_session_index(updates=backfilled)
        except Exception:
            logger.debug("Failed to persist last_activity_at backfill")
    for s in index:
        _sid = s.get('session_id')
        _stream_id = stream_manager.get_stream_id(_sid) if _sid else None
        s['active_stream_id'] = _stream_id
        s['is_streaming'] = _is_streaming_session(
            _sid,
            active_session_ids,
        )
    # Overlay any in-memory sessions that may be newer than the index
    index_map = {s['session_id']: s for s in index}
    with LOCK:
        for s in SESSIONS.values():
            _sid = s.session_id
            _stream_id = stream_manager.get_stream_id(_sid)
            index_map[_sid] = s.compact(
                include_runtime=True,
                active_session_ids=active_session_ids,
                active_stream_id=_stream_id,
            )
    result = sorted(index_map.values(), key=lambda s: (s.get('pinned', False), _session_sort_timestamp(s)), reverse=True)
    result = [s for s in result if not _hide_empty_untitled(
        s.get('title', 'Untitled'),
        s.get('message_count', 0),
        s.get('input_tokens', 0),
        s.get('created_at', 0),
        s.get('updated_at', 0),
    )]
    result = [s for s in result if not _hide_from_default_sidebar(s)]
    # Subagent exclusion — see _all_sessions_from_db() for the rationale.
    # Strict AND: drop only when BOTH the flag and the parent are present.
    result = [s for s in result
              if not (s.get('is_subagent_session') is True
                      and s.get('_parent_session_id'))]
    for s in result:
        if not s.get('profile'):
            s['profile'] = 'default'
    result = _append_archived_sessions(result)
    return result


def _all_sessions_from_json(active_session_ids):
    """Legacy fallback: build session list from JSON index or directory scan."""
    # Phase C: try index first for O(1) read; fall back to full scan
    if SESSION_INDEX_FILE.exists():
        try:
            return _all_sessions_from_index(active_session_ids)
        except Exception:
            logger.debug("Failed to load session index, falling back to full scan")
    # Full scan fallback
    out = []
    for p in SESSION_DIR.glob('*.json'):
        if p.name.startswith('_'): continue
        try:
            s = Session.load(p.stem)
            if s: out.append(s)
        except Exception:
            logger.debug("Failed to load session from %s", p)
    for s in SESSIONS.values():
        if all(s.session_id != x.session_id for x in out): out.append(s)
    out.sort(key=lambda s: (getattr(s, 'pinned', False), _session_sort_timestamp(s)), reverse=True)
    # Hide empty Untitled sessions from the UI entirely — kept consistent with the
    # DB-path filter above. No grace window: a 0-message Untitled session is
    # never shown regardless of age (#1171).
    result = [s.compact(include_runtime=True, active_session_ids=active_session_ids,
                        active_stream_id=stream_manager.get_stream_id(s.session_id))
              for s in out if not _hide_empty_untitled(
        s.title, len(s.messages), s.input_tokens, s.created_at, s.updated_at,
    )]
    result = [s for s in result if not _hide_from_default_sidebar(s)]
    # Subagent exclusion — see _all_sessions_from_db() for the rationale.
    # Strict AND: drop only when BOTH the flag and the parent are present.
    result = [s for s in result
              if not (s.get('is_subagent_session') is True
                      and s.get('_parent_session_id'))]
    for s in result:
        if not s.get('profile'):
            s['profile'] = 'default'
    result = _append_archived_sessions(result)
    return result


def _get_all_delegate_children_map(db) -> dict[str, list[dict]]:
    """Batch-query delegate subagent sessions: parent_id -> children map.

    One query fetches all child-session relations, avoiding an N+1 query
    problem. Only rows carrying the _delegate_from marker are returned so
    compressed continuations are excluded.

    Merge semantics (Issue #77): DB rows win — any session id that already
    has a state.db row is never re-entered through the cache (so the
    _delegate_from filter cannot be bypassed); cache-only placeholder
    children (created by subagent.start, not yet persisted) are synthesized
    from the in-memory SESSIONS cache and merged into their parent's list,
    making the list share the delegate badge's real-time data source. Each
    parent's list is then sorted newest-first by started_at descending
    (missing/None treated as 0). Returned entry keys are fixed to id, title,
    model, started_at, ended_at, message_count (parent_session_id is
    dropped).

    message_count counts only user + assistant messages (never tool/system),
    matching the frontend msg-row rendering logic.
    """
    try:
        rows = db._conn.execute(
            """
            SELECT s.id, s.title, s.model, s.started_at, s.ended_at,
                   (SELECT COUNT(*) FROM messages m
                    WHERE m.session_id = s.id
                    AND m.role IN ('user', 'assistant')) AS message_count,
                   s.parent_session_id
            FROM sessions s
            WHERE s.parent_session_id IS NOT NULL
            AND json_extract(COALESCE(s.model_config, '{}'), '$._delegate_from') IS NOT NULL
            ORDER BY s.started_at DESC
            """
        ).fetchall()

        children_map: dict[str, list[dict]] = {}
        for row in rows:
            row_dict = dict(row)
            parent_id = row_dict.pop('parent_session_id')
            if parent_id not in children_map:
                children_map[parent_id] = []
            children_map[parent_id].append(row_dict)

        # Merge in-memory placeholder children that have no state.db row yet.
        # Snapshot + attribute reads (memory-only, microseconds) happen under
        # LOCK; the sqlite row-existence query runs outside the lock so no
        # I/O is done while holding it. The function groups by every parent,
        # so each candidate is bucketed under its own parent_session_id.
        with LOCK:
            cached_candidates = []
            for s in SESSIONS.values():
                if not getattr(s, 'is_subagent_session', False):
                    continue
                parent_id = getattr(s, 'parent_session_id', None)
                if not parent_id:
                    continue
                cached_candidates.append((parent_id, {
                    'id': s.session_id,
                    'title': getattr(s, 'title', None) or '',
                    'model': getattr(s, 'model', None),
                    # Fallback must be a unix float (time.time()): state.db
                    # stores started_at as REAL, frontend types it as number,
                    # and clear-delegates sorts with c.get('started_at', 0) —
                    # an ISO string would TypeError and silently no-op.
                    'started_at': getattr(s, 'started_at', None) or time.time(),
                    'ended_at': None,
                    'message_count': sum(
                        1 for m in (getattr(s, 'messages', None) or [])
                        if isinstance(m, dict) and m.get('role') in ('user', 'assistant')
                    ),
                }))

        if cached_candidates:
            ids = [entry['id'] for _, entry in cached_candidates]
            existing_rows = db._conn.execute(
                "SELECT id FROM sessions WHERE id IN (%s)"
                % ",".join("?" * len(ids)),
                ids,
            ).fetchall()
            existing_ids = {r['id'] for r in existing_rows}
            for parent_id, entry in cached_candidates:
                # A row existing at all (marker or not) means the DB result
                # already governs this id — never let the cache re-introduce it.
                if entry['id'] in existing_ids:
                    continue
                children_map.setdefault(parent_id, []).append(entry)

        # Newest-first ordering (Issue #77 iteration 2): the DB half arrives
        # SQL-DESC, but cache-only placeholders were appended after it in
        # SESSIONS insertion order, so the streaming placeholder rendered at
        # the bottom. Re-sort every parent's list by started_at descending
        # (Python's stable sort keeps the SQL-DESC relative order for DB
        # rows). `or 0` guards None/missing started_at; DB rows are REAL
        # floats and synthesized entries are time.time() floats, so the key
        # is a uniform type.
        for pid in children_map:
            children_map[pid].sort(
                key=lambda c: c.get("started_at") or 0, reverse=True
            )

        return children_map
    except Exception:
        return {}


# ── Project helpers ──────────────────────────────────────────────────────────

def load_projects() -> list:
    """Load project list from disk. Returns list of project dicts."""
    if not PROJECTS_FILE.exists():
        return []
    try:
        return json.loads(PROJECTS_FILE.read_text(encoding='utf-8'))
    except Exception:
        return []

def save_projects(projects) -> None:
    """Write project list to disk."""
    PROJECTS_FILE.write_text(json.dumps(projects, ensure_ascii=False, indent=2), encoding='utf-8')


def import_cli_session(
    session_id: str,
    title: str,
    messages,
    model: str='unknown',
    profile=None,
    created_at=None,
    updated_at=None,
    workspace=None,
):
    """Create a new WebUI session populated with CLI messages.

    *workspace* is the CLI session's cwd from state.db (via
    get_cli_sessions()); when absent, fall back to the built-in Default
    workspace — there is no global "last workspace" state.

    Returns the Session object.
    """
    from app.api.config import normalize_model_prefix

    # Pre-condition: the session row must already exist in state.db.
    # CLI SDK and webui share state.db (via get_active_hermes_home());
    # the CLI chat turn creates the row with source='cli' before
    # _handle_session_import_cli reaches here (see Session.load check
    # in api/routes.py:_handle_session_import_cli). _sync_to_db no
    # longer auto-creates rows (webui-owned metadata writes must only
    # touch __webui columns; the SDK owns row creation). If we got
    # here with no row, that's an invariant violation — fail loud so
    # the upstream bug is visible, don't silently mask it with a
    # fallback create_session.
    db = _get_session_db()
    if db is not None and db.get_session(session_id) is None:
        raise RuntimeError(
            f"Cannot import CLI session {session_id}: row missing from "
            f"state.db. CLI SDK should have created it during the chat turn."
        )

    _imported_model = normalize_model_prefix(model)
    s = Session(
        session_id=session_id,
        title=title,
        workspace=workspace or str(DEFAULT_WORKSPACE),
        model=_imported_model,
        messages=messages,
        profile=profile,
        created_at=created_at,
        updated_at=updated_at,
    )
    # CLI sessions often carry no model (default 'unknown'); without a
    # routable identity the session must ask the user to pick one before
    # chatting.
    s.model_invalid = not Session._is_valid_model_identity(_imported_model)
    s.sync_webui_metadata(touch_updated_at=False)
    return s


# ── CLI session bridge ──────────────────────────────────────────────────────

# Snapshot TERMINAL_CWD once at import time: active WebUI chat turns
# temporarily mutate process-global os.environ['TERMINAL_CWD'] to the session
# workspace (streaming.py / routes.py), which must never leak into gateway/A2A
# session grouping on concurrent watcher polls or HTTP reads.
import os as _os_boot
_BOOT_TERMINAL_CWD = _os_boot.environ.get('TERMINAL_CWD', '').strip()


def _resolve_gateway_workspace() -> str:
    """Resolve the actual working directory for gateway sessions (no cwd in state.db).

    Priority: config.yaml terminal.cwd → boot-time TERMINAL_CWD → home directory.
    This mirrors the gateway process's own cwd resolution in gateway/run.py
    while ignoring per-turn WebUI mutations of ``os.environ['TERMINAL_CWD']``.
    """
    # 1. config.yaml terminal.cwd (canonical source for the gateway) — use cached config
    try:
        from app.api.config import get_config
        _cfg = get_config()
        _terminal_cfg = _cfg.get('terminal', {})
        if isinstance(_terminal_cfg, dict):
            _cfg_cwd = str(_terminal_cfg.get('cwd', '')).strip()
            if _cfg_cwd and _cfg_cwd not in {'.', 'auto', 'cwd'}:
                return str(Path(_cfg_cwd).expanduser().resolve())
    except Exception:
        pass
    # 2. Boot-time TERMINAL_CWD environment variable (never the live mutated os.environ)
    if _BOOT_TERMINAL_CWD and _BOOT_TERMINAL_CWD not in {'.', 'auto', 'cwd'}:
        return str(Path(_BOOT_TERMINAL_CWD).expanduser().resolve())
    # 3. Fall back to home directory
    return str(Path.home())


MESSAGING_SOURCE_TAGS = frozenset({
    'weixin', 'telegram', 'whatsapp', 'signal', 'line', 'discord', 'slack',
})


def session_source_category(source, parent_session_id=None) -> str:
    """Classify a state.db session `source` into a visibility category.

    - 'webui'     → WebUI-native sessions (always shown)
    - 'cli'       → hermes CLI sessions
    - 'cron'      → scheduled cron-job sessions
    - 'messaging' → IM/gateway platforms (weixin, telegram, discord, ...)
    - 'subagent'  → delegate subagent sessions (never shown in main list,
                     only as delegate children under their parent)

    Subagent detection uses ``parent_session_id`` (not ``source``) because
    webui-created subagents inherit HERMES_SESSION_SOURCE=webui and their
    DB source is 'webui', not 'subagent'.
    """
    if parent_session_id:
        return 'subagent'
    s = source or 'cli'  # NULL/empty → treat as CLI (matches legacy fallback)
    if s == 'webui':
        return 'webui'
    if s == 'cron':
        return 'cron'
    if s == 'cli':
        return 'cli'
    return 'messaging'


def session_visible(source, show_cli: bool, show_messaging: bool, show_cron: bool,
                    parent_session_id=None) -> bool:
    """Return True if a session with `source` should appear given the toggles."""
    category = session_source_category(source, parent_session_id)
    if category == 'webui':
        return True
    if category == 'cli':
        return bool(show_cli)
    if category == 'cron':
        return bool(show_cron)
    if category == 'subagent':
        return False  # Subagent sessions only appear as delegate children
    return bool(show_messaging)


def get_cli_sessions(show_cli: bool = True, show_messaging: bool = True,
                     show_cron: bool = False) -> list:
    """Read agent sessions from the SQLite store and return them as dicts in a
    format the WebUI sidebar can render alongside local sessions.

    Each of the three source categories (cli / messaging / cron) is included
    only when its corresponding toggle is on.  Returns empty list if the SQLite
    DB is missing or any error occurs -- the bridge is purely additive and
    never crashes the WebUI.
    """
    import os
    cli_sessions = []

    # Use the active WebUI profile's HERMES_HOME to find state.db.
    # The active profile is determined by what the user has selected in the UI
    # (stored in the server's runtime config). This means:
    #   - default profile  -> ~/.hermes/state.db
    #   - named profile X  -> ~/.hermes/profiles/X/state.db
    # We resolve the active profile's home directory rather than just using
    # HERMES_HOME (which is the server's launch profile, not necessarily the
    # active one after a profile switch).
    try:
        from app.api.profiles import get_active_hermes_home
        hermes_home = Path(get_active_hermes_home()).expanduser().resolve()
    except Exception:
        hermes_home = Path(os.getenv('HERMES_HOME', str(HOME / '.hermes'))).expanduser().resolve()

    db_path = hermes_home / 'state.db'
    if not db_path.exists():
        return cli_sessions

    # Try to resolve the active CLI profile so imported sessions integrate
    # with the WebUI profile filter (available since Sprint 22).
    try:
        from app.api.profiles import get_active_profile_name
        _cli_profile = get_active_profile_name()
    except ImportError:
        _cli_profile = None  # older agent -- fall back to no profile

    try:
        for row in read_importable_agent_session_rows(db_path, limit=200, log=logger, exclude_sources=None):
            sid = row['id']
            raw_ts = row['last_activity'] or row['started_at']
            # Prefer the CLI session's own profile from the DB; fall back to
            # the active CLI profile so sidebar filtering works either way.
            profile = _cli_profile  # CLI DB has no profile column; use active profile

            _source = row['source'] or 'cli'
            _parent_sid = row.get('parent_session_id')
            if not session_visible(_source, show_cli, show_messaging, show_cron,
                                   parent_session_id=_parent_sid):
                continue
            _title = row['title'] or row.get('first_user_message')
            if not _title and _source == 'cron' and sid.startswith('cron_'):
                # Extract job_id from session ID (cron_{job_id}_{timestamp})
                # and look up the human-friendly job name from jobs.json
                parts = sid.split('_')
                if len(parts) >= 3:
                    _job_id = parts[1]
                    try:
                        _jobs_path = hermes_home / 'cron' / 'jobs.json'
                        if _jobs_path.exists():
                            import json as _json
                            _jobs_data = _json.loads(_jobs_path.read_text())
                            for _j in _jobs_data.get('jobs', []):
                                if _j.get('id') == _job_id:
                                    _title = _j.get('name') or _title
                                    break
                    except Exception:
                        pass  # degrade gracefully
            _user_id = row.get('user_id') or os.environ.get('USER', 'default')
            # Use cwd from state.db as workspace when available (CLI sessions have a real working directory).
            # For sessions without cwd (gateway platforms), resolve the actual gateway working directory
            # from TERMINAL_CWD env var → config.yaml terminal.cwd → home directory.
            _cwd = row.get('cwd')
            _workspace = str(Path(_cwd).expanduser().resolve()) if _cwd else _resolve_gateway_workspace()
            _display_title = _title or f'{_source.title()} Session'
            _msg_count = row['message_count'] or row['actual_message_count'] or 0
            # Read-time clamp: last_seen_msg_count must never exceed message_count.
            # When last_seen > message_count, it means history was cleared or compressed.
            # Clamp to message_count (= "seen all current messages").
            _last_seen = row.get('last_seen_msg_count__webui')
            # CLI sessions without a stored seen-position have never been
            # opened in WebUI — treat as "fully seen" so they don't light
            # the unread dot permanently.
            _clamped_last_seen = min(_last_seen or 0, _msg_count) if _last_seen is not None else _msg_count
            cli_sessions.append({
                'session_id': sid,
                'title': _display_title,
                'workspace': _workspace,
                'model': row['model'] or None,
                'message_count': _msg_count,
                'last_seen_msg_count': _clamped_last_seen,
                'created_at': row['started_at'],
                'updated_at': raw_ts,
                'pinned': False,
                'archived': False,
                'project_id': None,
                'profile': profile,
                'source_tag': _source,
                'is_cli_session': not _parent_sid,
                'is_subagent_session': bool(_parent_sid),
                '_readonly': not _parent_sid,
                'user_id': _user_id,
                'active_stream_id': stream_manager.get_stream_id(sid),
            })
    except Exception as _cli_err:
        # DB schema changed, locked, or corrupted -- log warning so admins can diagnose.
        # Still degrade gracefully (don't crash the WebUI).
        import logging as _logging
        _logging.getLogger(__name__).warning(
            "get_cli_sessions() failed — check state.db schema or path (%s): %s",
            db_path, _cli_err,
        )
        return []

    return cli_sessions


def get_cli_session_messages(sid) -> list:
    """Read messages for a single CLI session from the SQLite store.
    Returns a list of {role, content, timestamp, tool_call_id, tool_name, tool_calls} dicts.
    Returns empty list on any error.
    """
    import os, json as _json
    try:
        import sqlite3
    except ImportError:
        return []

    try:
        from app.api.profiles import get_active_hermes_home
        hermes_home = Path(get_active_hermes_home()).expanduser().resolve()
    except Exception:
        hermes_home = Path(os.getenv('HERMES_HOME', str(HOME / '.hermes'))).expanduser().resolve()
    db_path = hermes_home / 'state.db'
    if not db_path.exists():
        return []

    try:
        with sqlite3.connect(str(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("""
                SELECT role, content, timestamp, tool_call_id, tool_name, tool_calls
                FROM messages
                WHERE session_id = ? AND active = 1
                ORDER BY timestamp ASC
            """, (sid,))
            msgs = []
            for row in cur.fetchall():
                # Skip internal metadata rows (session lifecycle markers)
                if row['role'] in ('session_meta',):
                    continue
                msg = {
                    'role': row['role'],
                    'content': row['content'],
                    'timestamp': row['timestamp'],
                }
                if row['tool_call_id']:
                    msg['tool_call_id'] = row['tool_call_id']
                if row['tool_name']:
                    msg['tool_name'] = row['tool_name']
                if row['tool_calls']:
                    try:
                        msg['tool_calls'] = _json.loads(row['tool_calls'])
                    except (_json.JSONDecodeError, TypeError):
                        pass  # keep as-is if unparseable
                msgs.append(msg)
    except Exception:
        return []
    return msgs


def delete_cli_session(sid) -> bool:
    """Delete a CLI session from state.db (messages + session row).
    Returns True if deleted, False if not found or error.
    """
    import os
    try:
        import sqlite3
    except ImportError:
        return False

    try:
        from app.api.profiles import get_active_hermes_home
        hermes_home = Path(get_active_hermes_home()).expanduser().resolve()
    except Exception:
        hermes_home = Path(os.getenv('HERMES_HOME', str(HOME / '.hermes'))).expanduser().resolve()
    db_path = hermes_home / 'state.db'
    if not db_path.exists():
        return False

    try:
        with sqlite3.connect(str(db_path)) as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM messages WHERE session_id = ?", (sid,))
            cur.execute("DELETE FROM sessions WHERE id = ?", (sid,))
            conn.commit()
            return cur.rowcount > 0
    except Exception:
        return False


# ── Notify stream helper ────────────────────────────────────────────────

def _notify_session_event(event_type: str, session, stream_id: str = None):
    """Push session event to the global notify stream.

    Takes a clone() snapshot to ensure data consistency even if the
    original session is mutated concurrently.
    event_type: 'upsert_session' | 'delete_session' | 'begin_stream'
    """
    from app.api.notify_stream import notify_stream
    from app.api.stream_manager import stream_manager
    snap = session.clone() if hasattr(session, 'clone') else session
    # Query whether this session currently has an active stream
    active_sid = stream_manager.get_stream_id(snap.session_id)
    # Push the read watermark as a clamped integer so the pushed value never
    # exposes the raw (nullable) field. The clamp shares its form with
    # compact(), but not its bound: here it is clamped against the message
    # count this push publishes (len(snap.messages)), while compact() clamps
    # against _metadata_message_count when set. The push-vs-DB count mismatch
    # is a known leftover (see Spec §11.3 L-1), out of scope for this change.
    _msg_count = len(snap.messages or [])
    # A delegated subagent session is never read in the sidebar (it is read
    # through its parent's delegate tree), so it must be pushed as fully seen:
    # the frontend filters it out of the visible session list, so an unread
    # push would light the Chat Panel dot with no item carrying the badge.
    # Mirrors the frontend's own derivation (source_tag === 'subagent' or
    # parent_session_id != null) so the push and the list filter agree.
    _is_subagent = (
        getattr(snap, 'source_tag', None) == 'subagent'
        or getattr(snap, 'parent_session_id', None) is not None
    )
    data = {
        'session_id': snap.session_id,
        'parent_session_id': snap.parent_session_id,
        'stream_id': stream_id,
        'active_stream_id': active_sid,
        'source_tag': getattr(snap, 'source_tag', None),
        'title': snap.title,
        'workspace': snap.workspace,
        'message_count': _msg_count,
        'last_seen_msg_count': min(int(snap.last_seen_msg_count or 0), _msg_count),
        'ts': time.time(),
        # Delegate children info — always included for consistent updates.
        # Defaults to False/0 when not explicitly set (e.g. from DB load).
        '_has_delegate_children': getattr(snap, '_has_delegate_children', False),
        '_delegate_children_count': getattr(snap, '_delegate_children_count', 0),
        '_delegate_running_count': getattr(snap, '_delegate_running_count', 0),
    }
    if _is_subagent:
        # Reported as fully seen (last_seen == message_count): a delegated
        # subagent has no sidebar item that could carry the unread badge.
        data['last_seen_msg_count'] = _msg_count
    notify_stream.put(event_type, data)


def _update_parent_delegate_count(parent_session_id: str):
    """Update parent session's delegate children count and notify frontend."""
    with LOCK:
        parent = SESSIONS.get(parent_session_id)
    if not parent:
        return
    _compute_delegate_info(parent)
    _notify_session_event('upsert_session', parent)


def _compute_compression_lineage(
    session_id: str,
    *,
    parent_session_id: str | None,
    end_reason: str | None,
) -> tuple[int, str, str]:
    """Walk the parent_session_id chain in the session index, returning
    (count, root, tip) for the lineage containing session_id.

    - count: total sessions in the same lineage (sharing the same root).
    - root:  the lineage's root session_id (the one with no parent).
    - tip:   the session_id passed in (the most recent segment).

    parent_session_id and end_reason are accepted for API stability and
    future use (e.g., cross-check the caller's claimed parent, or filter
    by end_reason once persisted). They are intentionally not used by
    the current implementation, which derives everything from the index.

    The index path is resolved at call time via the module-level
    SESSION_DIR (which tests reassign to a tmpdir) — NOT the import-time
    SESSION_INDEX_FILE constant — so tests can swap the path without
    polluting the production index. Without this, SESSION_INDEX_FILE is
    bound at import time and would keep pointing at the production
    path even after a test reassigns SESSION_DIR.
    """
    # Resolve the index path at call time (not import time) so tests
    # that swap api.models.SESSION_DIR take effect.
    _index_path = SESSION_DIR / "_index.json"
    try:
        with open(_index_path) as _f:
            _index = json.load(_f)
    except (FileNotFoundError, json.JSONDecodeError):
        # Missing / corrupt / mid-rebuild index → treat as a single-
        # session lineage (no chain visible from current state).
        return (1, session_id, session_id)

    parents: dict[str, str | None] = {
        entry['session_id']: entry.get('_parent_session_id')
        for entry in _index
        if isinstance(entry, dict) and 'session_id' in entry
    }

    # Walk back from session_id to find the lineage root (a session with
    # no parent_session_id). Memoized to keep total work O(n).
    _root_cache: dict[str, str | None] = {}

    def resolve_root(sid: str) -> str | None:
        if sid in _root_cache:
            return _root_cache[sid]
        seen: set[str] = set()
        cur = sid
        result: str | None = None
        while cur and cur not in seen:
            seen.add(cur)
            if cur not in parents:
                result = None
                break
            parent = parents[cur]
            if not parent:
                result = cur
                break
            cur = parent
        _root_cache[sid] = result
        return result

    root = resolve_root(session_id)
    if root is None:
        # session_id not in index → treat as a single-session lineage.
        return (1, session_id, session_id)

    count = sum(1 for sid in parents if resolve_root(sid) == root)
    return (count, root, session_id)


def _compute_delegate_info(session):
    """Compute delegate children info using cache-first strategy.

    Data source priority:
    1. SESSIONS cache → children list (real-time, has parent_session_id)
    2. DB → ended_at (accurate, persisted)
    3. StreamManager → active streams (real-time)
    """
    try:
        from app.api.stream_manager import stream_manager

        # 1. Get children from SESSIONS cache (real-time data)
        with LOCK:
            cached_children = [
                s for s in SESSIONS.values()
                if getattr(s, 'parent_session_id', None) == session.session_id
                and getattr(s, 'is_subagent_session', False)
            ]

        # 2. Get ended_at mapping from DB (persisted data)
        db_ended_map = {}
        try:
            db = _get_session_db()
            if db:
                rows = db._conn.execute(
                    "SELECT id, ended_at FROM sessions WHERE parent_session_id = ?",
                    (session.session_id,)
                ).fetchall()
                db_ended_map = {r['id']: r['ended_at'] for r in rows}
        except Exception:
            pass

        # 3. Compute running count
        active_ids = set(stream_manager.get_active_session_ids())
        running_count = 0
        for child in cached_children:
            # Prefer DB ended_at, fallback to cache attribute
            ended_at = db_ended_map.get(child.session_id) or getattr(child, 'ended_at', None)
            if not ended_at and child.session_id in active_ids:
                running_count += 1

        # 4. Merge children count (cache + DB, deduplicated)
        seen_ids = {c.session_id for c in cached_children}
        all_children_count = len(cached_children)
        for sid in db_ended_map:
            if sid not in seen_ids:
                all_children_count += 1

        logger.info(
            "[delegate_info] session=%s cached=%d db=%d active=%d running=%d",
            session.session_id[:12], len(cached_children), len(db_ended_map),
            len(active_ids), running_count
        )
        session._delegate_children_count = all_children_count
        session._has_delegate_children = all_children_count > 0
        session._delegate_running_count = running_count
    except Exception:
        pass  # non-fatal


# ── Stream end cache invalidation ─────────────────────────────────────────
# Register a callback so that when a stream ends (end_stream), the SESSIONS
# cache entry for that session is reloaded from state.db via copy_from(),
# and an upsert_session notification is pushed to all connected frontends.

def _setup_stream_cache_invalidation():
    from app.api.stream_manager import stream_manager
    def _on_stream_end(session_id: str):
        with LOCK:
            cached = SESSIONS.get(session_id)
        if cached:
            try:
                fresh = Session.load(session_id)
                if fresh:
                    with LOCK:
                        cached.copy_from(fresh)
                        if _is_delegated_session(fresh):
                            # copy_from preserves runtime fields and does not
                            # carry these DB-row values; keep the cached object
                            # and its watermark consistent with the fresh load.
                            cached._db_version = _delegated_db_version_from_session(fresh)
                            cached.ended_at = getattr(fresh, 'ended_at', None)
                            cached.message_count = getattr(fresh, 'message_count', None)
                            cached.rewind_count = getattr(fresh, 'rewind_count', 0)
                        cached._is_placeholder = False
                        SESSIONS.move_to_end(session_id)
                    _notify_session_event('upsert_session', cached)
            except Exception:
                # Best-effort: reads validate the watermark themselves, so a
                # failed refresh no longer leaves a permanently stale cache.
                logger.warning(
                    "stream-end cache reload failed for session %s",
                    session_id[:12], exc_info=True,
                )
    stream_manager.register_on_end(_on_stream_end)

_setup_stream_cache_invalidation()
