"""
Hermes Web UI -- SSE streaming engine and agent thread runner.
Includes Sprint 10 cancel support via CANCEL_FLAGS.
"""
import contextlib
import json
import logging
import os
import queue
import re
import threading
import time
import traceback
import copy
import uuid
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

from app.api.config import (
    STREAMS_LOCK, CANCEL_FLAGS, AGENT_INSTANCES, STREAM_PARTIAL_TEXT,
    LOCK, SESSIONS, SESSION_DIR,
    _get_session_agent_lock, _set_thread_env, _clear_thread_env,
    SESSION_AGENT_LOCKS, SESSION_AGENT_LOCKS_LOCK,
    resolve_model_provider, ReplayableStream,
)
from app.api.helpers import redact_session_data
from app.api.stream_manager import stream_manager
from app.api.metering import meter
from app.api.session_keys import PREFIX, note_session_key, sdk_session_key
from app.api.subagent_status import (
    delegate_result_is_error,
    effective_subagent_status,
    fix_completion_status,
    note_user_cancelled,
)

# Global lock for os.environ writes. Per-session locks (_agent_lock) prevent
# concurrent runs of the SAME session, but two DIFFERENT sessions can still
# interleave their os.environ writes. This global lock serializes the env
# save/restore around the entire agent run.
_ENV_LOCK = threading.Lock()
_REASONING_SEP_MARK = "<|reasoning_sep|>"

# Cap on the size of a tool's result string carried in the SSE `tool_complete`
# event.  The full result is still persisted in the session message content by
# the SDK; this cap only protects the live streaming UI from runaway payload
# sizes (e.g. read_file on a large file, terminal long stdout) and keeps the
# DOM-bound collapsed tool card from blowing up in height.
_MAX_TOOL_OUTPUT_CHARS = 50 * 1024  # 50 KB


def _truncate_tool_output(text, max_chars: int = _MAX_TOOL_OUTPUT_CHARS):
    """Cap a tool result string for the SSE `tool_complete` event payload.

    Returns ``(output, truncated)`` where ``output`` is the string suitable for
    inclusion in the SSE payload (possibly with a trailing marker) and
    ``truncated`` is a boolean for callers that want to emit a UI hint.
    Non-string inputs (None, dicts, etc.) are returned unchanged so callers
    can pass the raw SDK result without pre-checking the type.
    """
    if not isinstance(text, str):
        return text, False
    if len(text) <= max_chars:
        return text, False
    return (
        text[:max_chars] + '\n\n[... truncated for streaming display ...]',
        True,
    )

# Maps session_id → threading.Event, set when cancel_stream completes.
# _resolve_busy_handling in routes.py spin-waits on this event so a new
# /api/chat/start arriving mid-cancel waits for the cancel to finish
# instead of getting a 409 "session busy" error.
_CANCEL_EVENTS: dict = {}


# Sessions the user explicitly stopped via POST /api/chat/cancel, mapped to
# the stop timestamp.  A completion that arrives while the session is
# stopped is dropped instead of re-activating the cancelled session
# (issue #121).  Cleared when the session starts its next turn.
_STOPPED_SESSIONS: dict[str, float] = {}
_STOPPED_SESSIONS_LOCK = threading.Lock()


# Maps a delegate child's session id to the SDK subagent id that controls
# it.  The SDK relays both ids together on every child event, so the WebUI
# can keep them paired and interrupt one child without going through the
# parent's agent (issue #121 follow-up).
_CHILD_SUBAGENT_IDS: dict[str, str] = {}
_CHILD_SUBAGENT_IDS_LOCK = threading.Lock()


def record_child_subagent(child_session_id: str, subagent_id: str) -> None:
    """Pair a delegate child's session id with the SDK subagent id.

    The same child_session_id may be reused by a later child; the newer
    pairing replaces the older one on purpose, so a stale subagent id is
    never handed to the SDK.
    """
    # 'unknown' is the relay's placeholder when the SDK did not supply a
    # child session id; it must never be paired with a subagent id.
    if not child_session_id or child_session_id == "unknown" or not subagent_id:
        return
    with _CHILD_SUBAGENT_IDS_LOCK:
        _CHILD_SUBAGENT_IDS[str(child_session_id)] = str(subagent_id)


def lookup_child_subagent(child_session_id: str) -> str | None:
    """The SDK subagent id for *child_session_id*, or None when unknown."""
    if not child_session_id:
        return None
    with _CHILD_SUBAGENT_IDS_LOCK:
        return _CHILD_SUBAGENT_IDS.get(str(child_session_id))


def forget_child_subagent(child_session_id: str) -> None:
    """Drop the pairing for a child whose stream has been closed."""
    if not child_session_id:
        return
    with _CHILD_SUBAGENT_IDS_LOCK:
        _CHILD_SUBAGENT_IDS.pop(str(child_session_id), None)


def _import_interrupt_subagent():
    """Import the SDK's single-child interrupt primitive.

    Imported lazily on purpose: the SDK module pulls in optional
    dependencies (requests, httpx) that are not present in every
    deployment, and a module-level import would take the whole WebUI
    down when they are missing.
    """
    from tools.delegate_tool import interrupt_subagent
    return interrupt_subagent


def abort_subagent_session(child_session_id: str) -> bool:
    """Interrupt one delegate child; False when it is no longer running.

    Best effort by design: the child may have finished a moment ago, its
    pairing may already have been cleaned up, or the SDK may be
    unavailable.  None of those is an error — the caller only needs to
    know whether an interrupt was actually requested.
    """
    if not child_session_id:
        return False
    subagent_id = lookup_child_subagent(child_session_id)
    if not subagent_id:
        logger.debug("[abort] no subagent id known for child=%s", child_session_id)
        return False
    try:
        interrupt_subagent = _import_interrupt_subagent()
    except Exception:
        logger.debug(
            "[abort] SDK interrupt primitive unavailable for child=%s",
            child_session_id, exc_info=True,
        )
        return False
    try:
        aborted = bool(interrupt_subagent(subagent_id))
    except Exception:
        logger.debug(
            "[abort] interrupt failed for child=%s subagent=%s",
            child_session_id, subagent_id, exc_info=True,
        )
        return False
    if aborted:
        logger.info(
            "[abort] interrupted subagent=%s for child=%s",
            subagent_id, child_session_id,
        )
    else:
        logger.debug(
            "[abort] subagent=%s was no longer running (child=%s)",
            subagent_id, child_session_id,
        )
    return aborted


def mark_session_stopped(session_id: str) -> float:
    """Record that the user stopped *session_id*; return the stop time.

    An empty session id identifies no session, so nothing is recorded and
    ``0.0`` is returned.
    """
    if not session_id:
        return 0.0
    stopped_at = time.time()
    with _STOPPED_SESSIONS_LOCK:
        _STOPPED_SESSIONS[session_id] = stopped_at
    return stopped_at


def session_is_stopped(session_id: str) -> bool:
    """Whether *session_id* was stopped and has not started a new turn."""
    with _STOPPED_SESSIONS_LOCK:
        return bool(session_id) and session_id in _STOPPED_SESSIONS


def clear_session_stopped(session_id: str) -> None:
    """Drop the stop marker so the session's next turn is delivered normally."""
    with _STOPPED_SESSIONS_LOCK:
        _STOPPED_SESSIONS.pop(session_id, None)


# NOTE: BROWSER_CDP_URL is no longer written to os.environ here (nor is the
# old 19999 sentinel). Per-session CDP endpoints ride the ContextVar overrides
# in app.compat.env_overrides; the shared sentinel constant lives in
# app.compat.browser_cdp (still honored there for backward compatibility).

# Lazy import to avoid circular deps -- hermes-agent is on sys.path via api/config.py
try:
    from run_agent import AIAgent
except ImportError:
    AIAgent = None

def _get_or_stub_session(session_id: str):
    """Return a session object for *session_id*, or a lightweight stub if the
    session is not yet known to the WebUI (e.g. a child session created by the
    hermes-agent SDK whose metadata hasn't been synced to the WebUI store).

    Checks SESSIONS in-memory cache first (for placeholder sessions created
    during subagent.start), then falls back to DB via get_session().
    """
    from app.api.models import SESSIONS, LOCK
    # Check in-memory cache first (includes placeholder sessions)
    with LOCK:
        cached = SESSIONS.get(session_id)
    if cached is not None:
        return cached
    try:
        return get_session(session_id)
    except (KeyError, Exception):
        import types
        return types.SimpleNamespace(session_id=session_id)


# ── Deferred end_stream for subagent completion ──
# When a subagent completes, the child agent may still be writing
# final messages to state.db. We defer end_stream until ended_at
# is set (meaning the agent's close() has run and all messages are
# persisted). This prevents the frontend from loading incomplete data.
# Module scope (was nested in _run_agent_streaming) so the deferred
# close path can be unit-tested without spinning up an agent run.
def _deferred_end_stream(child_session_id: str):
    """Poll state.db until the child session's ended_at is set, then close the stream."""
    import sqlite3 as _sqlite3
    from pathlib import Path as _Path

    def _close_child_stream():
        # end_stream fires the models cache-invalidation
        # callback, which reloads the child's persisted state.
        # Reads also self-validate against state.db, so no
        # placeholder upgrade is needed here (the old branch
        # referenced an unbound _Session on this path).
        child_session = _get_or_stub_session(child_session_id)
        # 'done' must be pushed BEFORE end_stream(): close() clears the
        # subscriber queues and makes put() a no-op, and the WS drain loop
        # drops the bare close sentinel without forwarding anything.
        # ReplayableStream.close() documents 'done' as the sole completion
        # signal, so without this event the frontend never learns the child
        # ended and keeps streaming=true forever (switching to the finished
        # child then renders the stale StreamManager buffer).
        _push_child_done(child_session_id, child_session)
        stream_manager.end_stream(child_session)
        # The child is done: drop the pairing so a later
        # child that reuses the session id cannot inherit
        # a stale subagent id.
        forget_child_subagent(child_session_id)

    def _poll():
        try:
            from app.api.profiles import get_active_hermes_home
            _hermes_home = _Path(get_active_hermes_home()).expanduser().resolve()
        except Exception:
            _hermes_home = _Path(os.environ.get("HERMES_HOME", str(_Path.home() / ".hermes"))).expanduser().resolve()
        _db_path = _hermes_home / "state.db"
        if not _db_path.exists():
            # No state.db — fall back to immediate close
            _close_child_stream()
            return

        logger.info("[deferred_end_stream] Polling started for child %s", child_session_id[:12])
        for _i in range(60):  # max 60s (60 * 1s)
            time.sleep(1)
            try:
                conn = _sqlite3.connect(str(_db_path), timeout=5)
                row = conn.execute(
                    "SELECT ended_at FROM sessions WHERE id = ?",
                    (child_session_id,)
                ).fetchone()
                conn.close()
                if row and row[0] is not None:
                    # ended_at is set — agent has finished, messages are persisted.
                    # end_stream triggers the cache eviction callback registered
                    # in models.py (_setup_stream_cache_invalidation).
                    logger.info("[deferred_end_stream] ended_at detected for child %s after %ds, closing stream", child_session_id[:12], _i + 1)
                    _close_child_stream()
                    return
            except Exception:
                pass  # retry on next tick

        # Timeout — force close anyway to avoid leaking streams
        logger.warning("[deferred_end_stream] Timeout for child %s after 60s", child_session_id[:12])
        _close_child_stream()

    threading.Thread(target=_poll, daemon=True).start()


def _child_done_payload(child_session_id: str, child_session) -> dict:
    """Build the terminal 'done' payload for a child session's close.

    Mirrors the main-session done built in _run_agent_streaming —
    put('done', {'session': ..., 'usage': ...}) — so the frontend's
    case 'done' sees the same shape it handles for main sessions. The
    session snapshot is reloaded from state.db the same way the main
    path reloads before its done (all messages are persisted by the
    time ended_at is set); if that read fails, the in-memory session
    is used, and a bare stub still yields a valid minimal payload.
    The deferred close runs outside any agent run, so it has no token
    counts to report — zero usage, like the ephemeral-mode done.
    """
    src = child_session
    try:
        from app.api.models import Session as _SessionCls
        fresh = _SessionCls.load(child_session_id)
        if fresh is not None:
            src = fresh
    except Exception:
        pass  # fall back to the in-memory session below
    try:
        raw_session = src.compact() | {
            'messages': getattr(src, 'messages', None) or [],
            'tool_calls': getattr(src, 'tool_calls', None) or [],
        }
    except Exception:
        # _get_or_stub_session can return a bare stub for a session the
        # WebUI has never seen; carry its id so the payload stays valid.
        raw_session = {'session_id': child_session_id}
    return {
        'session': redact_session_data(raw_session),
        'usage': {'input_tokens': 0, 'output_tokens': 0, 'estimated_cost': 0},
    }


def _push_child_done(child_session_id: str, child_session) -> None:
    """Emit the terminal 'done' event on a child session's replay stream.

    Must run BEFORE stream_manager.end_stream(): end_stream() closes the
    ReplayableStream, after which put() silently drops the event and the
    subscriber queues are gone. Pushing unconditionally (rather than
    checking is_done()) is deliberate — subagent.complete may already
    have put a 'done' on this stream that never reached the client, and
    a second terminal event is idempotent for the frontend state machine.
    A failure here must never block the close itself.
    """
    stream = stream_manager.get_stream(child_session_id)
    if stream is None:
        return
    try:
        stream.put('done', _child_done_payload(child_session_id, child_session))
    except Exception:
        logger.warning(
            "[deferred_end_stream] failed to push done for child %s",
            child_session_id[:12],
            exc_info=True,
        )


def _get_ai_agent():
    """Return AIAgent class, retrying the import if the initial attempt failed.

    auto_install_agent_deps() in server.py may install missing packages after
    this module is first imported (common in Docker with a volume-mounted agent).
    Re-attempting the import here picks up the newly installed packages without
    requiring a server restart.
    """
    global AIAgent
    if AIAgent is None:
        try:
            from run_agent import AIAgent as _cls  # noqa: PLC0415
            AIAgent = _cls
        except ImportError:
            pass
    return AIAgent
from app.api.models import get_session, reopen_session_if_ended

# Fields that are safe to send to LLM provider APIs.
# Everything else (attachments, timestamp, _ts, etc.) is display-only


def _strip_thinking_markup(text: str) -> str:
    """Remove common reasoning/thinking wrappers from model text."""
    if not text:
        return ''
    s = str(text)
    s = re.sub(r'<think>.*?</think>', ' ', s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r'<\|channel\|>thought.*?<channel\|>', ' ', s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r'<\|turn\|>thinking\n.*?<turn\|>', ' ', s, flags=re.IGNORECASE | re.DOTALL)  # Gemma 4
    s = re.sub(r'^\s*(the|ther)\s+user\s+is\s+asking.*$', ' ', s, flags=re.IGNORECASE | re.MULTILINE)
    # Strip plain-text thinking preambles from models that don't use <think> tags (e.g. Qwen3).
    # These appear as the very first sentence of the assistant response and are not useful as titles.
    s = re.sub(
        r"^\s*(?:here(?:'s| is) (?:a |my )?(?:thinking|thought) (?:process|trace|through)\b[^\n]*\n?"
        r"|let me (?:think|work|reason|analyze|walk) (?:through|about|this|step)\b[^\n]*\n?"
        r"|i(?:'ll| will) (?:think|work|reason|analyze|break this down)\b[^\n]*\n?"
        r"|(?:okay|alright|sure|of course),?\s+let me\b[^\n]*\n?)",
        ' ', s, flags=re.IGNORECASE
    )
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def _strip_partial_for_cancel(text: str) -> str:
    """Strip thinking markup from partial streamed text on cancel (#893).

    Cancellation almost always happens mid-reasoning, so the partial
    buffer frequently contains an unclosed `` block.  Delegates to
    ``_strip_thinking_markup`` for the closed-block cases, then strips
    any unclosed opener to end-of-text.  An empty result here means
    "no visible content survived — caller should not persist a
    partial message".
    """
    if not text:
        return ''
    s = _strip_thinking_markup(text)
    s = re.sub(r'<think(?:ing)?\b[^>]*>.*$', ' ', s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r'<\|channel\|>thought.*$', ' ', s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r'<\|turn\|>thinking\n.*$', ' ', s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def _strip_xml_tool_calls(text: str) -> str:
    """Strip XML-style function_calls blocks that DeepSeek and similar models
    emit in their raw response text.  These blocks are processed separately as
    tool calls; leaving them in the assistant content causes them to render
    visibly in the chat bubble.

    Handles both complete blocks (<function_calls>…</function_calls>) and
    partial/orphaned opening tags that may appear at the tail of a stream.
    Also handles variants like <｜DSML｜function_calls> from DeepSeek on Bedrock.
    """
    if not text:
        return text
    s = str(text)
    # Check if contains any function_calls/DSML marker (case-insensitive)
    _lo = s.lower()
    if 'function_calls' not in _lo and 'dsml' not in _lo:
        return text
    
    _dsml_prefix = r'(?:\s*｜\s*DSML\s*[｜|]\s*)?'
    open_tag = rf'<{_dsml_prefix}function_calls'
    close_tag = rf'</{_dsml_prefix}function_calls>'
    # Strip complete blocks for both <function_calls> and <｜DSML｜function_calls>.
    s = re.sub(
        rf'{open_tag}>.*?{close_tag}',
        '',
        s,
        flags=re.IGNORECASE | re.DOTALL
    )
    # Strip orphaned/truncated opening tags, including missing ">" at stream tail.
    s = re.sub(
        rf'{open_tag}(?:>|$).*$',
        '',
        s,
        flags=re.IGNORECASE | re.DOTALL
    )
    # Remove malformed DSML fragments like "<｜DSML |" that can leak in tokens.
    s = re.sub(r'<\s*｜\s*DSML\s*[｜|]\s*', '', s, flags=re.IGNORECASE)
    return s.strip()






def _sanitize_messages_for_api(messages):
    """Return a copy of messages safe for LLM API consumption.

    Keeps API-relevant fields (role, content, tool_calls, tool_call_id, name,
    reasoning, timestamp, attachments).  Strips underscore-prefixed internal
    keys (_ts, _error, _partial, __webui state.db columns).

    Also removes:

    - Error messages (_error=True)
    - Orphaned tool results (tool_call_id not matching any assistant tool_calls)
    - Consecutive user messages (merged to maintain role alternation)
    """
    # First pass: collect all tool_call_ids declared by assistant messages.
    # Handles both OpenAI ('id') and Anthropic ('call_id') field names.
    valid_tool_call_ids: set = set()
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        if msg.get('role') == 'assistant':
            for tc in msg.get('tool_calls') or []:
                if isinstance(tc, dict):
                    tid = tc.get('id') or tc.get('call_id') or ''
                    if tid:
                        valid_tool_call_ids.add(tid)

    # Second pass: build the sanitized list, dropping orphaned tool messages.
    clean = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        # Skip persisted error markers — never send them to the LLM as prior context.
        if msg.get('_error'):
            continue
        role = msg.get('role')
        if role == 'tool':
            tid = msg.get('tool_call_id') or ''
            if not tid or tid not in valid_tool_call_ids:
                # Orphaned tool result — skip to avoid 400 from strict providers.
                continue
        # Build a copy that keeps API-relevant fields (role, content, tool_calls,
        # timestamp, etc.) and strips internal underscore-prefixed keys (_ts,
        # _error, _partial, __webui state.db columns).  Strictly-conformant
        # providers (Mercury-2, Inception, newer OpenAI) reject unknown schema
        # fields with 400, so internal storage metadata must not leak into the
        # API payload.  `_error` is already skipped above; stripping underscore
        # keys here is belt-and-suspenders.
        sanitized = {k: v for k, v in msg.items() if not k.startswith('_')}
        # Strip empty tool_calls — some providers (DeepSeek) reject []
        if isinstance(sanitized.get('tool_calls'), list) and not sanitized['tool_calls']:
            del sanitized['tool_calls']
        if sanitized.get('role'):
            clean.append(sanitized)

    # Merge consecutive user messages — strictly-conformant providers (Anthropic, etc.)
    # require strict role alternation (user/assistant/user/...).  A dangling user message
    # at the end of a session (e.g. from a crashed agent turn) followed by a new user
    # message would produce two adjacent user roles and trigger a 400 Bad Request.
    # We merge them by concatenating their content rather than dropping either message.
    # Note: merging only affects the copy sent to the LLM API; the original messages in
    # the session JSON are not modified, so the UI continues to display them separately.
    merged: list = []
    for msg in clean:
        if merged and merged[-1]['role'] == 'user' and msg['role'] == 'user':
            prev = merged[-1]
            prev_c = prev['content']
            cur_c = msg['content']
            # Normalise both sides to list-of-blocks for uniform handling.
            if isinstance(prev_c, str):
                prev_c = [{'type': 'text', 'text': prev_c}]
            if isinstance(cur_c, str):
                cur_c = [{'type': 'text', 'text': cur_c}]
            if not isinstance(prev_c, list):
                prev_c = [{'type': 'text', 'text': str(prev_c)}]
            if not isinstance(cur_c, list):
                cur_c = [{'type': 'text', 'text': str(cur_c)}]
            # [dedup-diagnostic] Log consecutive user message merging
            _prev_snip = str(prev.get('content', ''))[:80]
            _cur_snip = str(msg.get('content', ''))[:80]
            logger.debug(
                "[dedup-diagnostic] _sanitize_messages_for_api MERGE consecutive users | "
                "merged_pos=%d | prev_snip=%r | cur_snip=%r",
                len(merged) - 1, _prev_snip, _cur_snip,
            )
            print(
                f'[dedup] SANITIZE_MERGE pos={len(merged) - 1} '
                f'prev={_prev_snip!r} cur={_cur_snip!r}',
                flush=True,
            )
            prev['content'] = prev_c + cur_c
        else:
            merged.append(msg)

    # [dedup-diagnostic] Log final roles after sanitization
    _before_roles = [m.get('role', '?') for m in messages if isinstance(m, dict)]
    _after_roles = [m.get('role', '?') for m in merged]
    _has_merge = len(merged) < len(clean)
    if _has_merge or len(messages) > 6:
        logger.debug(
            "[dedup-diagnostic] _sanitize_messages_for_api done | "
            "before=%d after=%d | before_roles=%s | after_roles=%s | merged=%s",
            len(messages), len(merged), _before_roles, _after_roles, _has_merge,
        )
    return merged


def _distribute_inline_reasoning(messages):
    """Extract ``<think>…</think>`` blocks from each assistant message's
    content and copy them into the message's ``reasoning`` field.

    Models like DeepSeek, QwQ, and MiniMax embed chain-of-thought directly
    in the response text.  This function pulls those blocks out into the
    structured ``reasoning`` field so the frontend can render them as
    collapsible reasoning cards on each individual message.

    The ``content`` text is **not** modified — the ``<think>`` tags stay
    in place so they continue to participate in API context for subsequent
    turns.  The frontend already strips them at render time via
    ``strippedContent`` / ``extractThinkingText``.

    Already-populated ``reasoning`` fields (e.g. from the agent's native
    ``reasoning_content`` delta path) are left untouched.
    """
    import re as _re
    if not messages:
        return
    _THINK_RE = _re.compile(r'\s*<think>([\s\S]*?)</think>\s*', _re.IGNORECASE)
    for _m in messages:
        if not isinstance(_m, dict) or _m.get('role') != 'assistant':
            continue
        if _m.get('reasoning'):
            # reasoning already set by another path (e.g. reasoning=high)
            continue
        _content = _m.get('content')
        if not isinstance(_content, str) or not _content:
            continue
        _think_matches = list(_THINK_RE.finditer(_content))
        if not _think_matches:
            continue
        _parts = [_match.group(1).strip() for _match in _think_matches]
        _m['reasoning'] = '\n<|reasoning_sep|>\n'.join(
            p for p in _parts if p
        )


def _tool_result_snippet(raw) -> str:
    """Extract a compact result preview from a stored tool message payload."""
    text = str(raw or '')
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return str(data.get('output') or data.get('result') or data.get('error') or text)[:200]
    except Exception:
        pass
    return text[:200]


def _truncate_tool_args(args, limit: int = 6) -> dict:
    """Truncate tool args for compact session persistence."""
    out = {}
    if not isinstance(args, dict):
        return out
    for k, v in list(args.items())[:limit]:
        s = str(v)
        out[k] = s[:120] + ('...' if len(s) > 120 else '')
    return out


def _nearest_assistant_msg_idx(messages, msg_idx: int) -> int:
    """Find the closest preceding assistant message index for a tool result."""
    for idx in range(msg_idx - 1, -1, -1):
        msg = messages[idx]
        if isinstance(msg, dict) and msg.get('role') == 'assistant':
            return idx
    return -1


def _extract_tool_calls_from_messages(messages, live_tool_calls=None):
    """Build persisted tool-call summaries from final messages plus live progress fallback."""
    tool_calls = []
    pending_names = {}
    pending_args = {}
    pending_asst_idx = {}
    tool_msg_sequence = []

    for msg_idx, m in enumerate(messages or []):
        if not isinstance(m, dict):
            continue
        role = m.get('role')
        if role == 'assistant':
            content = m.get('content', '')
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get('type') == 'tool_use':
                        tid = part.get('id', '')
                        if tid:
                            pending_names[tid] = part.get('name', '')
                            pending_args[tid] = part.get('input', {})
                            pending_asst_idx[tid] = msg_idx
            for tc in (m.get('tool_calls') or []):
                if not isinstance(tc, dict):
                    continue
                tid = tc.get('id', '') or tc.get('call_id', '')
                fn = tc.get('function', {})
                name = fn.get('name', '')
                try:
                    args = json.loads(fn.get('arguments', '{}') or '{}')
                except Exception:
                    args = {}
                if tid and name:
                    pending_names[tid] = name
                    pending_args[tid] = args
                    pending_asst_idx[tid] = msg_idx
        elif role == 'tool':
            tid = m.get('tool_call_id') or m.get('tool_use_id', '')
            raw = m.get('content', '')
            seq = {'msg_idx': msg_idx, 'raw': raw, 'resolved': False}
            if tid:
                name = pending_names.get(tid, '')
                if name and name != 'tool':
                    tool_calls.append({
                        'name': name,
                        'snippet': _tool_result_snippet(raw),
                        'tid': tid,
                        'assistant_msg_idx': pending_asst_idx.get(tid, -1),
                        'args': _truncate_tool_args(pending_args.get(tid, {})),
                    })
                    seq['resolved'] = True
            tool_msg_sequence.append(seq)

    live = [tc for tc in (live_tool_calls or []) if isinstance(tc, dict) and tc.get('name')]
    if live:
        for seq_idx, seq in enumerate(tool_msg_sequence):
            if seq.get('resolved'):
                continue
            if seq_idx >= len(live):
                break
            live_tc = live[seq_idx]
            tool_calls.append({
                'name': live_tc.get('name', 'tool'),
                'snippet': _tool_result_snippet(seq.get('raw', '')),
                'tid': live_tc.get('tid', '') or '',
                'assistant_msg_idx': _nearest_assistant_msg_idx(messages, seq.get('msg_idx', -1)),
                'args': _truncate_tool_args(live_tc.get('args', {}), limit=4),
            })

    return tool_calls


def _sse(handler, event, data):
    """Write one SSE event to the response stream."""
    payload = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
    handler.wfile.write(payload.encode('utf-8'))
    handler.wfile.flush()


def _build_session_skills_block(skill_names: list) -> str:
    """Build the content inside <available_skills> for a session-bound skill list.

    Reads each skill's SKILL.md to extract the frontmatter name and description,
    matching the format produced by build_skills_system_prompt().
    Returns an empty string when skill_names is empty or all skills are missing.
    """
    if not skill_names:
        return ''
    try:
        from tools.skills_tool import SKILLS_DIR
        from agent.skill_utils import parse_frontmatter, extract_skill_description
    except ImportError:
        logger.debug('[webui] skill_utils not available for session skill binding')
        return ''

    lines = []
    for name in skill_names:
        try:
            matches = list(SKILLS_DIR.rglob(f'{name}/SKILL.md'))
            if not matches:
                logger.warning('[webui] skill not found for session binding: %s', name)
                continue
            skill_md = matches[0]
            raw = skill_md.read_text(encoding='utf-8')
            fm, _ = parse_frontmatter(raw)
            desc = extract_skill_description(fm)
            frontmatter_name = fm.get('name', name)
            if desc:
                lines.append(f'    - {frontmatter_name}: {desc}')
            else:
                lines.append(f'    - {frontmatter_name}')
        except Exception as _e:
            logger.debug('[webui] Failed to read skill %s for session binding: %s', name, _e)
            lines.append(f'    - {name}')

    if not lines:
        return ''
    return '  session-skills:\n' + '\n'.join(lines)


def _global_desktop_available() -> bool:
    """True when the shared browser desktop advertises a live receptionist.

    Chrome is self-healing (the receptionist respawns it over the pipe),
    so this is a cheap state-file read — no per-session bookkeeping.
    """
    from app.api.global_desktop import get_global_desktop
    ok = get_global_desktop().cdp_available()
    logger.debug("[cdp-resolve] global desktop available=%s", ok)
    return ok


def _resolve_personality_prompt(config_dict, personality_name):
    """Resolve a personality prompt from config.

    Args:
        config_dict: The full hermes config dict (as returned by get_config()).
        personality_name: Name of the personality to resolve, or None.

    Returns:
        The resolved prompt string, or None if not found / not configured.
    """
    if not personality_name:
        return None
    agent_cfg = config_dict.get('agent', {}) if isinstance(config_dict, dict) else {}
    personalities = agent_cfg.get('personalities', {})
    if not isinstance(personalities, dict) or personality_name not in personalities:
        return None
    pval = personalities[personality_name]
    if isinstance(pval, dict):
        parts = [pval.get('system_prompt', '') or pval.get('prompt', '')]
        if pval.get('tone'):
            parts.append('Tone: ' + pval['tone'])
        if pval.get('style'):
            parts.append('Style: ' + pval['style'])
        return '\n'.join(p for p in parts if p) or None
    return str(pval)


# ═══════════════════════════════════════════════════════════════════════════════
# Message post-processing helpers (extracted from _run_agent_streaming)
# ═══════════════════════════════════════════════════════════════════════════════


def _strip_xml_tool_calls_from_messages(messages):
    """Strip <hermes-tool-call> blocks from all assistant messages in-place."""
    for _m in messages:
        if isinstance(_m, dict) and _m.get('role') == 'assistant':
            _raw_content = _m.get('content')
            if isinstance(_raw_content, str):
                _cleaned = _strip_xml_tool_calls(_raw_content)
                if _cleaned != _raw_content:
                    _m['content'] = _cleaned
            elif isinstance(_raw_content, list):
                for _part in _raw_content:
                    if isinstance(_part, dict) and isinstance(_part.get('text'), str):
                        _part['text'] = _strip_xml_tool_calls(_part['text'])


def _stamp_timestamps_forward_backward(messages, start_idx, all_message_ts):
    """Stamp ``timestamp__webui`` using collected timestamps + backward-fill.

    *start_idx* limits stamping to ``messages[start_idx:]``.
    Messages that already have a truthy ``timestamp__webui`` are skipped
    (idempotent guard for re-application).
    """
    _ts_iter = iter(all_message_ts) if all_message_ts else iter([])
    _current_ts = None
    _new_range = range(start_idx, len(messages))
    # Forward pass: consume timestamps for user / assistant / tool messages
    for _i in _new_range:
        _m = messages[_i]
        if not isinstance(_m, dict):
            continue
        if _m.get('timestamp__webui'):
            continue  # already stamped
        if _m.get('role') in ('user', 'assistant', 'tool'):
            try:
                _current_ts = next(_ts_iter)
            except StopIteration:
                _current_ts = None
        if _current_ts is not None:
            _m['timestamp__webui'] = _current_ts
    # Backward-fill: any message still missing a timestamp inherits from
    # the nearest preceding message that has one.
    for _i in _new_range:
        _m = messages[_i]
        if not isinstance(_m, dict):
            continue
        if _m.get('timestamp__webui'):
            continue
        for _j in range(_i - 1, start_idx - 1, -1):
            _prev = messages[_j]
            if not isinstance(_prev, dict):
                continue
            _prev_ts = _prev.get('timestamp__webui')
            if _prev_ts and _prev_ts > 0:
                _m['timestamp__webui'] = _prev_ts
                break


def _message_text(content):
    """Flatten a message ``content`` value to plain text for matching."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for _part in content:
            if isinstance(_part, dict):
                _text = _part.get('text')
                if isinstance(_text, str):
                    parts.append(_text)
            elif isinstance(_part, str):
                parts.append(_part)
        return '\n'.join(parts)
    return '' if content is None else str(content)


def _new_turn_start_index(messages, msg_text, fallback):
    """Index of this turn's first message in the agent result list.

    ``run_conversation()`` receives ``_sanitize_messages_for_api(s.messages)``
    as its history, so the returned list can be shorter than ``s.messages``
    (consecutive user rows are merged, orphaned tool rows are dropped).
    Using ``len(s.messages)`` as the stamping boundary then starts past the
    first new messages and shifts every collected timestamp onto the wrong
    message.

    Locate the turn's own user message instead: the newest user message whose
    content contains *msg_text* (the SDK is called with
    ``workspace_ctx + msg_text``).  A steer or other mid-turn user message is
    newer but does not contain *msg_text*, so it is skipped.  Falls back to
    *fallback* when the message cannot be found.
    """
    if msg_text:
        for _idx in range(len(messages) - 1, -1, -1):
            _m = messages[_idx]
            if not isinstance(_m, dict) or _m.get('role') != 'user':
                continue
            if msg_text in _message_text(_m.get('content')):
                return _idx
    return fallback


def _tag_attachments(messages, msg_text, attachments):
    """Tag the matching user message with attachment filenames."""
    if not attachments or not msg_text:
        return
    for m in reversed(messages):
        if m.get('role') == 'user':
            content = str(m.get('content', ''))
            base_text = (
                msg_text.split('\n\n[Attached files:')[0].strip()
                if '\n\n[Attached files:' in msg_text
                else msg_text
            )
            if base_text[:60] in content or content[:60] in msg_text:
                m['attachments'] = attachments
                break


def _postprocess_messages(messages, *, start_idx=0,
                          msg_text=None, attachments=None,
                          all_message_ts=None, reasoning_text=None):
    """Apply all webui post-processing to a message list.

    *start_idx* restricts timestamp stamping to ``messages[start_idx:]``.
    XML stripping and reasoning distribution always operate globally.
    """
    # 1. Strip XML tool-call blocks (global — DB content is always raw)
    _strip_xml_tool_calls_from_messages(messages)

    # 2. Stamp timestamps (only messages[start_idx:])
    if all_message_ts is not None:
        _stamp_timestamps_forward_backward(messages, start_idx, all_message_ts)

    # 3. Distribute inline reasoning (global)
    _distribute_inline_reasoning(messages)

    # 4. Fallback reasoning text
    # Only attach the accumulated trace when NO assistant message already
    # carries per-message reasoning.  DeepSeek V4 etc. stream reasoning on each
    # tool-calling assistant via reasoning_content, which is copied to
    # `reasoning` before this runs — so `reasoning_text` (the whole-turn trace)
    # would otherwise duplicate that reasoning onto the last assistant message
    # (e.g. the final answer, which has no reasoning of its own).
    if reasoning_text and messages:
        _any_reasoning = any(
            isinstance(_rm, dict) and _rm.get('role') == 'assistant' and _rm.get('reasoning')
            for _rm in messages
        )
        if not _any_reasoning:
            for _rm in reversed(messages):
                if isinstance(_rm, dict) and _rm.get('role') == 'assistant':
                    _rm['reasoning'] = reasoning_text
                    break

    # 5. Tag attachments
    if attachments and msg_text:
        _tag_attachments(messages, msg_text, attachments)


def _session_has_live_delegations(session_id):
    """Whether the session still owns delegations that can deliver a completion.

    A live delegation (running / stalling / finalizing) will push its
    completion onto the shared queue later, and that queue has exactly one
    consumer per session: the process loop of the owning session. Treating
    such a session as idle strands the summary until the service restarts,
    so a failed lookup must not be the reason the loop stops.
    """
    try:
        from tools.async_delegation import has_live_for_session
        return bool(has_live_for_session(origin_ui_session_id=session_id))
    except Exception:
        logger.debug(
            "[process_loop] live-delegation lookup failed for session=%s",
            session_id[:12], exc_info=True,
        )
        return True


def _process_loop_should_exit(session, session_id):
    """Whether the session's process loop may stop after this tick.

    The idle clock alone is not enough to decide that: it only advances when
    the session itself does something, so a session that is merely waiting
    for a long-running delegation looks idle. The loop has to keep polling
    while that delegation is alive, because its completion arrives on the
    shared queue and nobody else can deliver it.
    """
    try:
        from app.api.config import get_idle_timeout
        if time.time() - session._process_loop_last_active <= get_idle_timeout():
            return False
    except Exception:
        logger.debug(
            "[process_loop] idle-timeout lookup failed for session=%s",
            session_id[:12], exc_info=True,
        )
        return False
    return not _session_has_live_delegations(session_id)


def _ensure_process_loop(session, session_id):
    """Ensure the session has exactly one active process loop."""
    if hasattr(session, '_process_loop_thread') and session._process_loop_thread and session._process_loop_thread.is_alive():
        session._process_loop_last_active = time.time()
        logger.debug("[_ensure_process_loop] already alive for session=%s", session_id[:12])
        return
    logger.debug("[_ensure_process_loop] creating new process loop for session=%s", session_id[:12])

    session._process_loop_stop.clear()
    session._process_loop_last_active = time.time()

    def _process_loop():
        """Session-level main loop, only responsible for draining completion events."""
        logger.debug("[process_loop] started for session=%s", session_id[:12])
        _poll_count = 0
        while not session._process_loop_stop.wait(timeout=1.0):
            try:
                _poll_count += 1
                # Drain before the exit decision: a completion that already
                # sits on the shared queue has to be picked up before the loop
                # may stop, otherwise it waits for a service restart to be
                # replayed. The SDK publishes the event while the delegation
                # is still finalizing, so draining first never misses one.
                _drain_process_notifications_for_session(session, session_id)
                if _process_loop_should_exit(session, session_id):
                    logger.debug("[process_loop] idle timeout for session=%s", session_id[:12])
                    break
                if _poll_count % 30 == 1:  # log every 30s
                    from tools.process_registry import process_registry
                    logger.debug("[process_loop] polling session=%s count=%d queue=%d", session_id[:12], _poll_count, process_registry.completion_queue.qsize())
            except Exception as e:
                logger.warning("[process_loop] error for session=%s: %s", session_id[:12], e)
        logger.debug("[process_loop] exited for session=%s", session_id[:12])

    session._process_loop_thread = threading.Thread(
        target=_process_loop, daemon=True,
        name=f"process-{session_id[:8]}",
    )
    session._process_loop_thread.start()


def _abandon_completion_delivery(event, claim, stream_id=None):
    """Undo a claimed-but-undelivered completion. Order matters.

    Requeueing before releasing would let another consumer pop the copy while
    our claim is still fresh, so it would look like a duplicate and be dropped.
    Imports are local so this stays usable without a live SDK registry.
    """
    from tools.process_registry import process_registry
    from tools.async_delegation import release_event_delivery

    if stream_id:
        stream_manager.cleanup_by_stream_id(stream_id)
    release_event_delivery(event, claim)
    process_registry.completion_queue.put(event)


def _drop_stopped_completion(event, claim, session_id, delegation_id):
    """Terminally drop a completion for a session the user stopped (#121).

    The event was already claimed, so the WebUI owns the delivery right and
    may decide to drop it.  ``drop_completion_delivery`` marks the durable
    row ``dropped``, which keeps ``restore_undelivered_completions`` from
    replaying it after a restart.  A failing drop must NOT fall back to
    delivering: re-activating a cancelled session is worse than one replay
    after a restart.

    *event* is the claimed completion, accepted so the caller can pass the
    event it already holds; the durable row is identified by
    *delegation_id* and owned by *claim*.
    """
    try:
        from tools.async_delegation import drop_completion_delivery
    except ImportError:
        logger.debug(
            "[drain] SDK delivery API unavailable; stopped session=%s", session_id,
        )
        return
    try:
        drop_completion_delivery(delegation_id, claim)
    except Exception:
        logger.warning(
            "[drain] drop failed for stopped session delegation_id=%s session=%s",
            delegation_id, session_id, exc_info=True,
        )
        return
    logger.info(
        "[drain] dropped completion for stopped session delegation_id=%s session=%s",
        delegation_id, session_id,
    )


def _cleanup_stream_after_run(session, stream_id):
    """End the stream even when the session could not be loaded."""
    if session is not None:
        stream_manager.end_stream(session, stream_id)
    else:
        # end_stream digs into session.session_id and would raise a second
        # AttributeError that masks the original failure and leaks the maps.
        stream_manager.cleanup_by_stream_id(stream_id)


# Ack retry deadlines, seconds measured from the first failure. Both stay
# inside the SDK's 300s claim freshness window: T1 ends the `delivered`
# attempts, T2 hard-stops the `dropped` fallback with headroom to spare.
_PENDING_ACK_T1_SECONDS = 240.0
_PENDING_ACK_T2_SECONDS = 290.0


@dataclass
class _PendingAck:
    """A delivered completion whose ack failed; retried across ticks (issue #82)."""

    event: dict
    claim: str
    delegation_id: str
    first_failed_at: float
    attempts: int = 1


def _retry_pending_acks(session):
    """Retry acks the drain registered after a failed first attempt (issue #82).

    Called at the top of every tick, before the busy early return, so a
    streaming turn cannot defer the ack. Never requeues and never releases
    the claim (issue #78): the report already reached the user.
    """
    try:
        pending = getattr(session, "_pending_acks", None)
        if not pending:
            return
        # A completed-but-unacked delegation is not "live", so the idle clock
        # is the only thing keeping the poller alive during the retry window.
        # Refresh it here exactly like the busy branch does: without this, a
        # non-default idle_timeout under T2 (~290s) exits the loop mid retry
        # and strands the pending ack until the service restarts (issue #82).
        session._process_loop_last_active = time.time()
        from tools.async_delegation import (
            complete_event_delivery,
            drop_completion_delivery,
        )
        now = time.time()
        for ack in list(pending):
            elapsed = now - ack.first_failed_at
            if elapsed < _PENDING_ACK_T1_SECONDS:
                ack.attempts += 1
                try:
                    complete_event_delivery(ack.event, ack.claim)
                except Exception:
                    continue
                pending.remove(ack)
                logger.warning(
                    "[drain] ack retried ok delegation_id=%s attempts=%d",
                    ack.delegation_id, ack.attempts,
                )
            elif elapsed < _PENDING_ACK_T2_SECONDS:
                # The report reached the user, so `delivered` is the honest
                # state and is always tried first. Once T1 proves the write
                # cannot land, `dropped` is the SDK's explicit "never replay"
                # terminal: both helpers share the same WHERE predicate, so
                # dropping only closes the restart-replay window instead of
                # leaving the row pending forever (issue #82).
                ack.attempts += 1
                try:
                    drop_completion_delivery(ack.delegation_id, ack.claim)
                except Exception:
                    continue
                pending.remove(ack)
                logger.warning(
                    "[drain] ack fallback dropped delegation_id=%s attempts=%d",
                    ack.delegation_id, ack.attempts,
                )
            else:
                pending.remove(ack)
                logger.warning(
                    "[drain] ack unresolved delegation_id=%s attempts=%d",
                    ack.delegation_id, ack.attempts,
                )
    except ImportError:
        return
    except Exception as e:
        logger.warning("[drain] pending ack retry error: %s", e, exc_info=True)


def _drain_process_notifications_for_session(session, session_id):
    """Deliver at most one completion event per tick; requeue the rest."""
    _retry_pending_acks(session)
    if stream_manager.get_stream_id(session_id) is not None:
        # A turn is already streaming for this session. Popping the completion
        # here would consume its durable claim and drop the only in-process
        # copy (issue #75) — leave it in the shared queue and retry next tick.
        # Refresh the idle clock: nothing else touches it during a long turn,
        # so the 3600s idle timeout would otherwise kill the poller mid-turn.
        session._process_loop_last_active = time.time()
        return
    try:
        from tools.process_registry import process_registry
        from tools.async_delegation import claim_event_delivery, complete_event_delivery

        session_key = sdk_session_key(session_id)

        def _owns_current_session_event(evt):
            """Exact-match events for the current session."""
            sk = str(evt.get("session_key") or "")
            origin_ui = str(evt.get("origin_ui_session_id") or "")
            target_sid = origin_ui
            if not target_sid and sk.startswith(PREFIX):
                target_sid = sk.split(":")[-1]
            return target_sid == session_id

        queue_size = process_registry.completion_queue.qsize()
        if queue_size > 0:
            logger.debug("[drain] session=%s queue_size=%d", session_id[:12], queue_size)

        drained = process_registry.drain_notifications(
            session_key=session_key,
            owns_event=_owns_current_session_event,
        )
        if not drained:
            return
        # Hand back every event we are not delivering this tick before any
        # fallible work: the queue is the single source of truth (issue #75).
        for extra_event, _extra_text in drained[1:]:
            process_registry.completion_queue.put(extra_event)
        event, synthetic_message = drained[0]
        delegation_id = str(event.get("delegation_id") or "?")
        # The SDK builds the completion message from the same optimistic
        # statuses delegate_tool produces, so a child that died on exhausted
        # API retries is rendered as "(status=completed ...)". Rewrite only
        # the mislabeled status tokens (anchored to the SDK's exact label
        # shapes) before the message is injected into the parent turn (#94).
        synthetic_message = fix_completion_status(synthetic_message, event)
        # The SDK's message invites a re-dispatch and renders an interrupted
        # child as "interrupted before completing", so the parent re-spawns the
        # child the user just stopped. Say plainly that the stop was the user's
        # decision (issue #121 follow-up).
        synthetic_message = note_user_cancelled(synthetic_message, event)
        logger.debug(
            "[drain] event type=%s child=%s session=%s",
            event.get("type", "?"),
            str(event.get("session_id", "?"))[:12],
            session_id[:12],
        )

        try:
            claim = claim_event_delivery(event, "webui-process-loop")
        except Exception as e:
            # Claim failed: there is no token to release (issue #81) — put the
            # event back and retry on the next tick.
            process_registry.completion_queue.put(event)
            # Refresh the idle clock: otherwise the 3600s idle timeout would
            # kill the poller before the next tick redelivers this event.
            session._process_loop_last_active = time.time()
            logger.warning(
                "[drain] claim failed, event requeued delegation_id=%s session=%s: %s",
                delegation_id, session_id, e, exc_info=True,
            )
            return
        if claim is None:
            # Another consumer holds a fresh claim; our copy is a duplicate.
            logger.debug(
                "[drain] claim held elsewhere, dropping local copy delegation_id=%s",
                delegation_id,
            )
            return

        # The user stopped this session: delivering the completion now would
        # re-activate the cancelled session (issue #121).
        if session_is_stopped(session_id):
            _drop_stopped_completion(event, claim, session_id, delegation_id)
            return

        try:
            sid = stream_manager.begin_stream(session)
        except Exception:
            logger.warning(
                "[drain] begin_stream raised delegation_id=%s session=%s",
                delegation_id, session_id[:12], exc_info=True,
            )
            _abandon_completion_delivery(event, claim)
            return
        if sid is None:
            session._process_loop_last_active = time.time()
            logger.info(
                "[drain] session busy, completion requeued delegation_id=%s session=%s",
                delegation_id, session_id[:12],
            )
            _abandon_completion_delivery(event, claim)
            return

        # This synthetic completion message is the turn's user message, so its
        # display timestamp seed must be the delivery time.  The drain path
        # bypasses _handle_chat_start, the only other writer of this field;
        # leaving it stale makes the completion bubble (and anything stamped
        # while the boundary is off) show the previous user turn's time.
        session._pending_user_message_ts = time.time()

        try:
            # Normalize model — same logic as _handle_chat_start.
            # Bare names (e.g. "deepseek-v4-flash") lose the provider hint,
            # causing resolve_runtime_provider to fall back to OpenRouter.
            _drain_model = session.model
            try:
                from app.api.models import Session as _DrainSession
                _stored = str(_drain_model or '').strip()
                if not (_stored.startswith("@") and ":" in _stored):
                    from app.api.routes import _resolve_compatible_session_model
                    _drain_model, _ = _resolve_compatible_session_model(_drain_model)
                    _drain_model = _DrainSession._normalize_model(_drain_model)
                # else: the stored @provider:model identity is authoritative
                # (model__webui, issue #55) — never strip the provider hint.
            except Exception:
                pass
            thr = threading.Thread(
                target=_run_agent_streaming,
                args=(session_id, synthetic_message, _drain_model, session.workspace, sid, None, True),
                daemon=True,
            )
            thr.start()
        except Exception:
            logger.warning(
                "[drain] failed to start stream delegation_id=%s session=%s",
                delegation_id, session_id[:12], exc_info=True,
            )
            _abandon_completion_delivery(event, claim, stream_id=sid)
            return

        session._process_loop_last_active = time.time()
        try:
            complete_event_delivery(event, claim)
        except Exception:
            logger.warning(
                "[drain] ack failed delegation_id=%s session=%s (attempt=1, retry scheduled)",
                delegation_id, session_id[:12], exc_info=True,
            )
            # Delivery already happened: never requeue and never release
            # (issue #78). Register the failed ack so the next tick retries
            # it instead of leaving the row pending for restart replay
            # (issue #82).
            if getattr(session, "_pending_acks", None) is None:
                session._pending_acks = []
            session._pending_acks.append(
                _PendingAck(
                    event=event,
                    claim=claim,
                    delegation_id=delegation_id,
                    first_failed_at=time.time(),
                )
            )
            # Keep the poller alive across the retry window (issue #82),
            # matching the claim-failure path above.
            session._process_loop_last_active = time.time()
    except ImportError:
        pass
    except Exception as e:
        logger.warning("[drain] error for session=%s: %s", session_id[:12], e)


def _on_session_title(
    new_title: str,
    source: str = 'llm',
    *,
    session_id: str,
    put,
    sessions_get,
) -> None:
    """SDK -> WebUI title push callback.

    Wired onto AIAgent._on_session_title by _run_agent_streaming() at three
    sites (ephemeral agent, cache-hit refresh, cache-miss construction). The
    SDK invokes this from its auto-title daemon thread with signature
    (title, source); see agent/turn_context.py —
    ``title_callback=getattr(agent, "_on_session_title", None)``.

    Per-request dependencies (session_id, put, sessions_get) are bound via
    functools.partial at the wire-up site. This function is module-level so
    it can be unit-tested without spinning up a full chat stream.

    Source semantics:
    - ``'derived'`` (stage 1, deterministic from user message): deliberately
      suppressed. Forwarding it would cause sidebar flicker
      (Untitled -> noisy derived -> final LLM). The SDK still persists it to
      state.db as a fallback; we just don't push it to the frontend.
    - ``'llm'`` or anything else (stage 2+): forwarded to frontend as a
      'title' SSE event; in-memory Session.title is also updated so the
      next done-event payload is consistent.
    """
    try:
        title_str = str(new_title or '').strip()
        if not title_str:
            return
        if source == 'derived':
            logger.debug(
                '[title-callback] stage1 derived (suppressed for UX); '
                'session=%s title=%r',
                session_id[:12], title_str,
            )
            return
        # Stage 2 'llm' (or any other source): push to frontend.
        _s = sessions_get(session_id)
        if _s is not None:
            _s.title = title_str
        try:
            put('title', {
                'session_id': session_id,
                'title': title_str,
                'source': source,
            })
        except Exception:
            # The SDK invokes this from its auto-title daemon thread, which
            # can outlive the agent thread that created the put() closure. If
            # the SSE queue has already been GC'd, the put() call may raise;
            # log and continue — the title has already been persisted to db
            # by the SDK at this point.
            logger.debug(
                '[title-callback] put() failed (queue closed?); '
                'session=%s title=%r source=%s',
                session_id[:12], title_str, source,
                exc_info=True,
            )
            return
        logger.debug(
            '[title-callback] session=%s title=%r source=%s',
            session_id[:12], title_str, source,
        )
    except Exception:
        logger.warning(
            'Failed to emit title callback for session %s',
            session_id, exc_info=True,
        )


# ── Provider billing / zero-balance detection (issue #38) ─────────────────────
# Error fragments that mark a provider response as credit/balance exhaustion.
# Mirrors the hermes-agent error classifier's billing patterns so a key with
# no remaining balance is classified as quota even when the wording falls
# outside the older, narrower list.
_QUOTA_ERROR_PATTERNS = (
    'insufficient credit',
    'credit balance',
    'credits exhausted',
    'credits have been exhausted',
    'quota_exceeded',
    'insufficient_quota',
    'quota exceeded',
    'exceeded your current quota',
    'insufficient balance',
    'balance is insufficient',
    'account balance is too low',
    'insufficient funds',
    'out of funds',
    'run out of funds',
    'no usable credits',
    'top up your credits',
    'requires available credits',
    'payment required',
    'billing hard limit',
    'balance_depleted',
    '余额不足',
)


def _is_quota_error(text) -> bool:
    """True when *text* looks like an exhausted-credit / zero-balance error."""
    lowered = str(text or '').lower()
    if not lowered:
        return False
    return any(pattern in lowered for pattern in _QUOTA_ERROR_PATTERNS)


# The SDK rejects agent construction when the configured provider has no API
# key, with a message that names config.yaml and the provider env var.  That
# is actionable for a CLI operator but confusing in the WebUI; classify it so
# both stream error paths can show a short, Settings-oriented message.
_MISSING_KEY_ERROR_FRAGMENTS = (
    'no api key was found',
    'is set in config.yaml but no api key',
)

_DEFAULT_MODEL_INVALID_MESSAGE = (
    'Default model is not valid. Please configure it in Settings.'
)
_DEFAULT_MODEL_INVALID_HINT = (
    "The API key for the default model's provider is missing or was removed. "
    'Re-add the key in Settings → Model Providers, or choose another model.'
)
_CURRENT_MODEL_INVALID_MESSAGE = (
    'Current model is not valid. Please pick another model or re-add the '
    "provider's API key in Settings."
)
_CURRENT_MODEL_INVALID_HINT = (
    "The API key for this model's provider is missing or was removed. "
    'Re-add the key in Settings → Model Providers, or pick another model.'
)


def _missing_key_wording(runs_configured_default: bool) -> tuple[str, str, str]:
    """Label, message and hint for a missing provider API key.

    The wording follows the conversation, not the model value: a brand-new
    conversation runs the configured default, so it talks about "the default
    model"; an existing session runs the model the user picked for it, so it
    talks about "the current model" — calling that "the default model" is
    misleading even when the two happen to be the same model (issue #44
    follow-up).
    """
    if runs_configured_default:
        return (
            'Default model not available',
            _DEFAULT_MODEL_INVALID_MESSAGE,
            _DEFAULT_MODEL_INVALID_HINT,
        )
    return (
        'Current model not available',
        _CURRENT_MODEL_INVALID_MESSAGE,
        _CURRENT_MODEL_INVALID_HINT,
    )


def _is_missing_key_error(text) -> bool:
    """True when *text* is the SDK's "provider set but no API key" error."""
    lowered = str(text or '').lower()
    return any(fragment in lowered for fragment in _MISSING_KEY_ERROR_FRAGMENTS)


def _ensure_failed_user_message(s, msg_text) -> None:
    """Keep a failed turn's user message in the transcript (issue #38).

    When a stream dies before ``run_conversation`` assigns its result to
    ``s.messages``, the frontend's completion reload replaces the optimistic
    bubble with the backend transcript and the user's message disappears.
    If the latest user message does not contain *msg_text*, append it — in
    memory and in state.db — mirroring ``cancel_stream``'s documented
    exception to the WebUI-no-message-writes rule.  No-op when the message
    is already present (the usual case: the SDK persists the inbound turn
    before the first LLM call).
    """
    if not msg_text:
        return
    existing = s.messages or []
    for _m in reversed(existing):
        if isinstance(_m, dict) and _m.get('role') == 'user':
            _content = _m.get('content')
            if isinstance(_content, str):
                if msg_text in _content:
                    return  # already in the transcript
            elif isinstance(_content, list):
                if any(
                    isinstance(_b, dict) and msg_text in str(_b.get('text') or '')
                    for _b in _content
                ):
                    return
            break  # only inspect the most recent user message
    _now = time.time()
    _new_msg = {
        'role': 'user',
        'content': msg_text,
        'timestamp': int(_now),
        'timestamp__webui': _now,
    }
    _pending_original = getattr(s, '_pending_original_message', None)
    if _pending_original:
        _new_msg['original_content__webui'] = _pending_original
        s._pending_original_message = None
    s.messages = list(existing) + [_new_msg]
    try:
        from app.api.models import _get_session_db
        _db = _get_session_db()
        if _db is not None:
            _db.append_message(
                session_id=s.session_id, role='user', content=msg_text,
            )
    except Exception:
        logger.debug(
            'Failed to persist failed-turn user message for %s',
            getattr(s, 'session_id', '?'), exc_info=True,
        )
    try:
        s.sync_webui_metadata()
    except Exception:
        logger.debug(
            'Failed to sync webui metadata after failed-turn user message for %s',
            getattr(s, 'session_id', '?'), exc_info=True,
        )


def _pending_approval_entry(stored, request_id=None):
    """Select the ``_pending[session_id]`` entry an approval event belongs to.

    ``stored`` is the raw per-session value: a single dict (legacy agent
    shape) or a list of entry dicts (routes.submit_pending queue shape).
    For a list, the entry whose ``request_id`` matches wins; with no match
    the first entry still lacking an ``approval_id`` is chosen. Returns
    ``None`` when there is no candidate. Callers must hold the approval
    module's ``_lock`` when *stored* came from ``_pending``.
    """
    if isinstance(stored, dict):
        return stored
    if isinstance(stored, list):
        if request_id:
            for cand in stored:
                if isinstance(cand, dict) and cand.get("request_id") == request_id:
                    return cand
        for cand in stored:
            if isinstance(cand, dict) and not cand.get("approval_id"):
                return cand
    return None


def _stamp_pending_approval_id(entry):
    """Return the ``approval_id`` for a streamed approval event.

    Reuses the id already on *entry*; otherwise generates a uuid4 hex and
    backfills it onto the entry so respond's by-id pop, the give-up
    monitor, and the replay marker can all pair against the same id.
    A missing or non-dict *entry* yields a fresh id with nothing to
    backfill. Caller must hold the approval module's ``_lock`` when
    *entry* lives in ``_pending``.
    """
    if not isinstance(entry, dict):
        return uuid.uuid4().hex
    if not entry.get("approval_id"):
        entry["approval_id"] = uuid.uuid4().hex
    return entry["approval_id"]


def _gateway_approval_entry(queue, request_id=None):
    """Select the live gateway entry an approval event belongs to.

    ``queue`` is the SDK's ``_gateway_queues[session_id]`` list of
    ``_ApprovalEntry`` objects.  The entry whose ``request_id`` matches
    the event wins; with no match the first entry still lacking an
    ``approval_id`` is chosen (the common case: the live approval was
    just enqueued and carries no id yet).  Returns ``None`` when there is
    no candidate.  Callers must hold the approval module's ``_lock``.
    """
    if not queue:
        return None
    if request_id:
        for entry in queue:
            data = getattr(entry, "data", None)
            if isinstance(data, dict) and data.get("request_id") == request_id:
                return entry
    for entry in queue:
        data = getattr(entry, "data", None)
        if isinstance(data, dict) and not data.get("approval_id"):
            return entry
    return None


def _stamp_gateway_approval_id(session_id, data, preferred=None):
    """Return the ``approval_id`` a live gateway approval must carry.

    In production the approval that reaches the UI is the SDK's
    ``_ApprovalEntry`` in ``tools.approval._gateway_queues``; the
    ``_pending`` queue the repo owns is empty.  The notify callback
    receives ``dict(entry.data)`` -- a COPY -- so an id minted for the
    streamed event never reaches the entry the SDK later resolves.
    Without the backfill the by-id pop in routes.py has nothing to pop.

    This writes the minted (or reused) id into the gateway entry's own
    ``data`` dict, under the approval module's lock, for the
    ``approval_id`` field only.  That dict is the one the SDK's
    ``resolve_gateway_approval`` matches against, so from now on the
    gateway entry, the streamed event, the respond by-id pop, the
    resolution marker and the replay filter all share ONE id.

    An id already present on the entry is never replaced, and calling
    this twice for the same entry returns the same id.  With no gateway
    entry (no SDK, unknown session) a fresh id is still returned so the
    streamed event always carries one.

    *preferred* is an id the caller already resolved elsewhere (the
    repo-owned ``_pending`` entry, or the event payload itself).  It is
    written onto a gateway entry that has no id yet, so both queues
    carry ONE id; an entry that already has an id keeps it.
    """
    request_id = (data or {}).get("request_id")
    try:
        import tools.approval as _approval
    except ImportError:
        aid = uuid.uuid4().hex
        if isinstance(data, dict):
            data.setdefault("approval_id", aid)
        return aid  # no SDK: stamp only, nothing to backfill
    try:
        # NOTE: tools.approval._lock is a plain (non-reentrant) Lock, so it
        # must never be acquired while this thread already holds it.
        with _approval._lock:
            queues = getattr(_approval, "_gateway_queues", None) or {}
            queue = queues.get(sdk_session_key(session_id)) or []
            entry = _gateway_approval_entry(queue, request_id)
            if entry is None:
                aid = uuid.uuid4().hex
            else:
                entry_data = getattr(entry, "data", None)
                if not isinstance(entry_data, dict):
                    aid = uuid.uuid4().hex
                else:
                    existing = entry_data.get("approval_id")
                    if existing:
                        aid = existing  # never replace an id that is already set
                    else:
                        aid = preferred or uuid.uuid4().hex
                        entry_data["approval_id"] = aid
    except Exception:
        logger.debug("[approval-id] gateway stamp failed for session=%s",
                     str(session_id)[:12], exc_info=True)
        aid = uuid.uuid4().hex
    # The streamed event carries the SAME id as the gateway entry.
    if isinstance(data, dict):
        data["approval_id"] = aid
    return aid


# ── Approval give-up monitor (issue #92, scenario 1) ─────────────────────────
# The backend give-up paths (natural deadline, interrupt deny, YOLO switch)
# only drop the gateway queue entry and never write to the stream, so a
# timed-out approval leaves a live-looking card on screen and in replay
# history.  Started at both `approval` put points, this bounded daemon
# thread watches the gateway queue and stamps
# approval_resolved{reason: timeout} once the entry disappears unresponded.
_APPROVAL_GIVEUP_POLL_S = 1.0
_APPROVAL_GIVEUP_MARGIN_S = 30.0
_active_giveup_monitors: set[tuple[str, str]] = set()
_active_giveup_monitors_lock = threading.Lock()


def _start_approval_giveup_monitor(q, put_fn, session_id: str,
                                   approval_data: dict, cancel_event) -> None:
    """Stamp approval_resolved(timeout) when a gateway approval dies unresponded."""
    aid = approval_data.get('approval_id')
    if not aid:
        return  # Task 1 guarantees production events carry one
    rid = approval_data.get('request_id') or ''
    key = (session_id, rid or aid)
    with _active_giveup_monitors_lock:
        if key in _active_giveup_monitors:
            return  # duplicate delivery must not spawn a second monitor
        _active_giveup_monitors.add(key)
    threading.Thread(
        target=_approval_giveup_monitor_loop,
        args=(q, put_fn, session_id, aid, rid, key, cancel_event),
        name='approval-giveup',
        daemon=True,
    ).start()


def _gateway_entries_alive(entries, rid: str) -> bool:
    """Liveness rule for one poll of ``list_gateway_approvals``.

    With a ``request_id`` the entry must pair by that id; without one,
    only an empty queue counts as gone.  External queue entries never
    carry ``approval_id``, so liveness must never be judged by it — a
    foreign entry would otherwise be mistaken for ours and killed.
    """
    entries = [e for e in entries or [] if isinstance(e, dict)]
    if rid:
        return any(e.get('request_id') == rid for e in entries)
    return bool(entries)


def _clear_giveup_pending_entry(approval_mod, session_id: str, aid: str) -> None:
    """Best-effort removal of the residual ``_pending`` entry after a stamp.

    Handles both stored shapes: the legacy single dict (one approval per
    session) and the routes.submit_pending list-of-dicts queue.  Only
    entries carrying this approval's id are removed; a newer unrelated
    approval (different id) or an entry that never got an id is left
    untouched so cleanup can never kill a live prompt.
    """
    try:
        key = sdk_session_key(session_id)
        with approval_mod._lock:
            stored = approval_mod._pending.get(key)
            if isinstance(stored, dict):
                if stored.get('approval_id') == aid:
                    approval_mod._pending.pop(key, None)
            elif isinstance(stored, list):
                kept = [e for e in stored
                        if not (isinstance(e, dict) and e.get('approval_id') == aid)]
                if len(kept) != len(stored):
                    if kept:
                        approval_mod._pending[key] = kept
                    else:
                        approval_mod._pending.pop(key, None)
    except Exception:
        pass  # best-effort cleanup; never fail the monitor's exit


def _current_session_stream(session_id: str):
    """Resolve the session's CURRENT stream, or None when it has none.

    The give-up monitor outlives the turn that started it: a reconnect
    opens a new stream for the session, and the turn's own stream is
    closed and unregistered when the turn ends.  The respond marker
    (Task 3) and the timeout stamp therefore have to be read from and
    written to the stream that is current *at that moment*, not the one
    captured at turn start.
    """
    try:
        stream_id = stream_manager.get_stream_id(session_id)
        if not stream_id:
            return None
        return stream_manager.get_stream_by_id(stream_id)
    except Exception:
        logger.debug("[approval-giveup] stream lookup failed for session=%s",
                     str(session_id)[:12], exc_info=True)
        return None


def _approval_giveup_monitor_loop(q, put_fn, session_id: str, aid: str,
                                  rid: str, key, cancel_event) -> None:
    """Bounded poll loop: alive -> wait, dead -> grace re-check -> stamp.

    Thread lifetime is capped at timeout + margin plus at most one grace
    poll tick; waiting on cancel_event each round wakes it promptly so a
    finished stream never leaks the thread.  The registry entry is
    discarded on every exit path.
    """
    try:
        try:
            import tools.approval as _approval
        except ImportError:
            return  # approval module unavailable: nothing to monitor
        try:
            timeout = int(_approval._get_approval_timeout())
        except Exception:
            timeout = 300  # mirrors the config default
        deadline = time.monotonic() + timeout + _APPROVAL_GIVEUP_MARGIN_S
        while not cancel_event.is_set() and time.monotonic() < deadline:
            # Wait first each round so cancel_event wakes us promptly.
            if cancel_event.wait(_APPROVAL_GIVEUP_POLL_S):
                break
            try:
                entries = _approval.list_gateway_approvals(
                    sdk_session_key(session_id))
            except ImportError:
                return  # module shape changed mid-flight: exit unmarked
            except Exception:
                # A backend hiccup (unknown session key, type error, ...)
                # must never kill the monitor: that is the failure this
                # whole feature exists to prevent.  Skip this round and
                # retry on the next tick; liveness stays unconfirmed, so
                # nothing is stamped.
                logger.debug(
                    "[approval-giveup] list_gateway_approvals failed for "
                    "session=%s", str(session_id)[:12], exc_info=True)
                continue
            if _gateway_entries_alive(entries, rid):
                continue  # still pending: stay alive until the deadline
            # Entry disappeared: one grace tick narrows the respond race.
            if cancel_event.wait(_APPROVAL_GIVEUP_POLL_S):
                break
            try:
                entries = _approval.list_gateway_approvals(
                    sdk_session_key(session_id))
            except ImportError:
                return
            except Exception:
                logger.debug(
                    "[approval-giveup] grace re-check failed for session=%s",
                    str(session_id)[:12], exc_info=True)
                continue  # retry the whole check; never stamp on doubt
            if _gateway_entries_alive(entries, rid):
                return  # revived during grace: never kill a live approval
            # One resolution point for both the marker re-check and the
            # stamp: the session's CURRENT stream (a reconnect may have
            # replaced the turn-start stream, and the turn-start stream is
            # closed once the turn ends, which would silently drop the
            # stamp).  The captured stream stays the fallback.
            current = _current_session_stream(session_id)
            target = current if current is not None else q
            if any(ev == 'approval_resolved'
                   and (data or {}).get('approval_id') == aid
                   for ev, data in target.replay()):
                return  # respond marker landed first
            stamp = {'approval_id': aid, 'reason': 'timeout'}
            if current is not None:
                current.put('approval_resolved', stamp)
            else:
                put_fn('approval_resolved', stamp)
            _clear_giveup_pending_entry(_approval, session_id, aid)
            return
    finally:
        with _active_giveup_monitors_lock:
            _active_giveup_monitors.discard(key)


def _run_agent_streaming(session_id, msg_text, model, workspace, stream_id, attachments=None, drain_message=False, *, ephemeral=False, runs_configured_default=False):
    """Run agent in background thread, writing SSE events to stream_manager.

    When ephemeral=True, session mutations are skipped — used by /btw to get
    a streaming answer without persisting to the parent session.

    ``runs_configured_default`` marks a brand-new conversation (the welcome
    state sends the configured default); an existing session runs the model
    the user picked for it, so its messages talk about "the current model"
    instead of "the default model" (issue #44 follow-up).
    """
    # A new turn revives the session: drop the stop marker so a child
    # completion may be delivered again (issue #121).  Every turn goes
    # through this entry point -- the /btw and background-task paths pass
    # a DIFFERENT session id, so they never clear the parent session's
    # marker by accident.
    clear_session_stopped(session_id)
    q = stream_manager.get_stream_by_id(stream_id)
    if q is None:
        return
    # One key for the whole turn (issue #92): the SDK keys every approval
    # structure by get_current_session_key(), so the ContextVar/thread-env
    # bindings, the notify registration, the gateway_session_key kwarg and
    # the unregister must all use the SAME string.  Deriving it once here
    # makes that invariant hold by construction instead of depending on
    # separate expressions agreeing.
    _sdk_key = sdk_session_key(session_id)
    _stream_t0 = time.monotonic()  # issue #8: time-to-first-token reference
    s = None
    _rt = {}
    old_cwd = None
    old_exec_ask = None
    old_gateway_session = None
    old_hermes_home = None

    # ── MCP Server Discovery (lazy import, idempotent) ──
    # discover_mcp_tools() is called here (rather than at server startup) so that
    # the hermes-agent package is fully initialized before we try to connect.
    # It is safe to call multiple times — already-connected servers are skipped.
    # Join the startup MCP prewarm first (issue #8): discovery takes a
    # cross-process flock, and a chat racing the server's own prewarm-mcp
    # thread spins the SDK's 240 x 0.5s lock-retry loop even within the same
    # process.  Bounded wait (no-op when no prewarm is active); we still run
    # discovery afterwards so config changes added after boot are picked up.
    try:
        from app.api.prewarm import wait_for_mcp_discovery
        wait_for_mcp_discovery(timeout=150.0)
        from tools.mcp_tool import discover_mcp_tools
        discover_mcp_tools()
    except Exception:
        pass  # MCP not available or not configured — non-fatal

    # Sprint 10: create a cancel event for this stream
    cancel_event = threading.Event()
    with STREAMS_LOCK:
        CANCEL_FLAGS[stream_id] = cancel_event
        STREAM_PARTIAL_TEXT[stream_id] = ''  # start accumulating partial text (#893)

    # Register this stream with the global streaming meter
    meter().begin_session(stream_id)

    # Metering ticker — emits a metering event at 1 Hz while sessions are active.
    # When get_interval() returns >= 10.0 (no active sessions), the ticker exits
    # so no idle readings are emitted and the SSE consumer sees nothing.
    _metering_stop = threading.Event()

    def _metering_ticker():
        while True:
            interval = meter().get_interval()
            if interval >= 10.0:
                break  # nothing active — stop the ticker
            if _metering_stop.wait(interval):
                break  # stream was cancelled or ended — exit
            stats = meter().get_stats()
            stats['session_id'] = stream_id
            put('metering', stats)

    _metering_thread = threading.Thread(target=_metering_ticker, daemon=True)
    _metering_thread.start()

    def put(event, data):
        # If cancelled, drop all further events except the cancel event itself
        if cancel_event.is_set() and event not in ('cancel', 'error'):
            return
        try:
            q.put(event, data)  # ReplayableStream.put() writes to history + fans out to subscribers
        except Exception:
            logger.debug("Failed to put event to queue")

    # Initialised here (before any code that may raise) so the outer `finally`
    # block can safely check `if _checkpoint_stop is not None` even when an
    # exception fires before the checkpoint thread is created (Issue #765).
    _checkpoint_stop = None
    _ckpt_thread = None
    _agent_lock = None
    try:
        s = get_session(session_id)

        if not ephemeral:
            # A new turn on an ended session must clear ended_at, mirroring the
            # SDK CLI resume path. Best-effort; never blocks the turn.
            reopen_session_if_ended(session_id)

        # 确保 session 有活跃的主循环（对齐 CLI 的 process_loop）
        _ensure_process_loop(s, session_id)

        put('phase', {'stage': 'initializing'})

        # For drain-loop messages (async delegation completions), send a
        # user_message event so the frontend can display the synthetic user
        # message bubble.  Regular user messages are optimistically added by
        # the frontend before startChat, so they don't need this event.
        if drain_message:
            put('user_message', {
                'text': msg_text,
                'ts': time.time(),
            })
        s.workspace = str(Path(workspace).expanduser().resolve())
        s.model = model

        _agent_lock = _get_session_agent_lock(session_id)
        # TD1: set thread-local env context so concurrent sessions don't clobber globals

        # Resolve profile home for this agent run — use the session's own profile
        # (stamped at new_session() time from the client's S.activeProfile) so that
        # two concurrent tabs on different profiles don't clobber each other via the
        # process-level active-profile global.  Falls back gracefully.
        try:
            from app.api.profiles import get_hermes_home_for_profile
            _profile_home = str(get_hermes_home_for_profile(getattr(s, 'profile', None)))
        except ImportError:
            _profile_home = os.environ.get('HERMES_HOME', '')

        # Check the shared browser desktop early — needed for the proxy
        # stripping below. The receptionist is the only CDP surface; the
        # in-process browser_cdp patch resolves it per session.
        _cdp_ok = _global_desktop_available()

        # ── Concurrency-safe session context (ContextVar, per-thread) ──
        # set_session_vars uses ContextVar so each _run_agent_streaming thread
        # has its own HERMES_SESSION_KEY. This prevents child processes from
        # inheriting a wrong session_key when multiple agents run concurrently.
        # The key is the turn's single _sdk_key (see the top of this
        # function), so the session key the agent thread binds is the same
        # value the approval registry is keyed by.
        from gateway.session_context import set_session_vars, clear_session_vars
        _session_ctx_tokens = set_session_vars(
            session_key=_sdk_key,
            session_id=session_id,
            ui_session_id=session_id,
            source="webui",
            cwd=str(s.workspace),
            cron_session="",
        )

        # When the shared browser desktop is up, strip proxy vars from the
        # session env: agent-browser's HTTP client ignores NO_PROXY and
        # routes ALL connections through HTTP_PROXY, including the
        # 127.0.0.1 receptionist. A None override value removes the key
        # in _IsolatedPopen.
        _proxy_unset = (
            dict(HTTP_PROXY=None, HTTPS_PROXY=None,
                 http_proxy=None, https_proxy=None)
            if _cdp_ok else {}
        )
        # NOTE: BROWSER_CDP_URL is deliberately NOT injected here — neither
        # into this override dict nor into the global os.environ. The single
        # source of truth for the browser endpoint is the global desktop
        # state ($HERMES_WEBUI_STATE_DIR/browser_desktop.json):
        # in-process SDK readers get it via the app.compat.browser_cdp patch
        # (receptionist URL + session id), and the agent-browser wrapper
        # resolves the same file from HERMES_SESSION_KEY in the child env.
        _set_thread_env(
            TERMINAL_CWD=str(s.workspace),
            HERMES_EXEC_ASK='1',
            HERMES_SESSION_KEY=_sdk_key,
            HERMES_UI_SESSION_ID=session_id,
            HERMES_HOME=_profile_home,
            HERMES_GATEWAY_SESSION='1',
            **_proxy_unset,
        )
        # ── os.environ mutation (under global lock) ──────────────────────
        # BROWSER_CDP_URL is never written to the global os.environ (see the
        # note above); the global key is left entirely to the user (CLI
        # /browser connect). No session code writes, deletes, or restores it.
        with _ENV_LOCK:
            old_cwd = os.environ.get('TERMINAL_CWD')
            old_exec_ask = os.environ.get('HERMES_EXEC_ASK')
            old_gateway_session = os.environ.get('HERMES_GATEWAY_SESSION')
            old_hermes_home = os.environ.get('HERMES_HOME')
            os.environ['TERMINAL_CWD'] = str(s.workspace)
            os.environ['HERMES_EXEC_ASK'] = '1'
            os.environ['HERMES_GATEWAY_SESSION'] = '1'
            if _profile_home:
                os.environ['HERMES_HOME'] = _profile_home
        # Lock released — agent runs without holding it
        # Register a gateway-style notify callback so the approval system can
        # push the `approval` SSE event the moment a dangerous command is
        # detected, without waiting for the next on_tool() poll cycle.
        # Without this, the agent thread blocks inside the terminal tool
        # waiting for approval that the UI never knew to ask for, leaving
        # the chat stuck in "Thinking…" forever.
        _approval_registered = False
        _unreg_notify = None
        try:
            from tools.approval import (
                register_gateway_notify as _reg_notify,
                unregister_gateway_notify as _unreg_notify,
            )
            # The SDK keys its approval state by get_current_session_key(),
            # i.e. the key this agent thread bound above.  Register (and
            # later resolve) under that same _sdk_key so registration and
            # lookup cannot disagree (issue #92: the card never appeared
            # because the bare session id was registered here).
            note_session_key(session_id, _sdk_key)

            def _approval_notify_cb(approval_data):
                # The callback gets a COPY of the entry's data; the entry's
                # own dict is stamped below, under the module lock, for the
                # approval_id field only.
                data = dict(approval_data)
                try:
                    from tools.approval import _lock as _ap_lock, _pending as _ap_pending
                    with _ap_lock:
                        _aid = _stamp_pending_approval_id(
                            _pending_approval_entry(
                                _ap_pending.get(_sdk_key),
                                data.get('request_id')))
                except ImportError:
                    _aid = uuid.uuid4().hex
                _aid = _stamp_gateway_approval_id(session_id, data, _aid)
                data.setdefault('approval_id', _aid)
                put('approval', data)
                _start_approval_giveup_monitor(
                    q, put, session_id, data, cancel_event)
            _reg_notify(_sdk_key, _approval_notify_cb)
            _approval_registered = True
        except ImportError:
            logger.debug("Approval module not available, falling back to polling")

        _clarify_registered = False
        _unreg_clarify_notify = None
        try:
            from app.api.clarify import (
                register_gateway_notify as _reg_clarify_notify,
                unregister_gateway_notify as _unreg_clarify_notify,
            )

            def _clarify_notify_cb(clarify_data):
                put('clarify', clarify_data)

            _reg_clarify_notify(session_id, _clarify_notify_cb)
            _clarify_registered = True
        except ImportError:
            logger.debug("Clarify module not available, falling back to polling")

        def _clarify_callback_impl(question, choices, sid, cancel_evt, put_event):
            """Bridge Hermes clarify prompts to the WebUI."""
            # Issue #91: clarify_timeout_sec is the single source of truth;
            # re-read on every entry so settings changes take effect without
            # a restart. get_clarify_timeout() falls back to 600 on bad values.
            from app.api.config import get_clarify_timeout
            timeout = get_clarify_timeout()
            choices_list = [str(choice) for choice in (choices or [])]
            data = {
                'question': str(question or ''),
                'choices_offered': choices_list,
                'session_id': sid,
                'kind': 'clarify',
                'clarify_id': uuid.uuid4().hex,
                'requested_at': time.time(),
            }
            try:
                from app.api.clarify import submit_pending as _submit_clarify_pending, clear_pending as _clear_clarify_pending
            except ImportError:
                return (
                    "The user did not provide a response within the time limit. "
                    "Use your best judgement to make the choice and proceed."
                )

            entry = _submit_clarify_pending(sid, data)
            deadline = time.monotonic() + timeout
            while True:
                if cancel_evt.is_set():
                    _clear_clarify_pending(sid)
                    return (
                        "The user did not provide a response within the time limit. "
                        "Use your best judgement to make the choice and proceed."
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _clear_clarify_pending(sid)
                    # Issue #21: the prompt is dead — stamp the stream so a
                    # later replay cannot re-serve it and clients dismiss now.
                    try:
                        put_event('clarify_resolved', {
                            'clarify_id': data['clarify_id'],
                            'reason': 'timeout',
                        })
                    except Exception:
                        pass  # best-effort; never block the fallback return
                    return (
                        "The user did not provide a response within the time limit. "
                        "Use your best judgement to make the choice and proceed."
                    )
                if entry.event.wait(timeout=min(1.0, remaining)):
                    response = str(entry.result or "").strip()
                    return (
                        response
                        or "The user did not provide a response within the time limit. "
                           "Use your best judgement to make the choice and proceed."
                    )

        try:
            _first_output_logged = False  # gates one-shot [ttft]: first LLM output of ANY kind
            _text_token_logged = False    # gates one-shot [first-text]: first visible text token
            _reasoning_text = ''  # accumulates reasoning/thinking trace for persistence
            _live_tool_calls = []  # tool progress fallback when final messages omit tool IDs
            _message_started = False  # tracks whether current assistant message row has been started
            _all_message_ts = []  # [user_msg_ts?, msg_start_ts1, msg_start_ts2, ...]

            # ── Turn-boundary tracking for multi-tool sub-turn detection ──────
            # When the model produces multiple tool_use blocks in a single
            # assistant response, the SDK calls tool_progress_callback for each
            # tool sequentially.  We must emit only ONE message_start per
            # assistant turn so the frontend doesn't create spurious extra
            # assistant rows (which then mismatch on reload).
            #
            # Strategy:
            #   stream_delta_callback(None) fires once per assistant turn
            #   (after model output, before tool execution) for ALL turns
            #   with tool calls — including tool-only turns where content
            #   is empty.  on_token(None) handles this and increments
            #   _turn_id.  This is more reliable than _thinking (which
            #   only fires when assistant_message.content is non-empty).
            #
            #   on_token (real tokens) uses _on_token_turn_id != _turn_id
            #   to detect "first token of a new turn".
            #
            #   tool.started uses _tool_batch_id to ensure only the first
            #   tool in a batch emits message_start.
            _turn_id = 0              # incremented by on_token(None)
            _on_token_turn_id = -1    # _turn_id when on_token last emitted
            _text_emitted_this_turn = False
            _tool_batch_id = -1       # _turn_id of last tool.started batch

            # ── Seed with user message timestamp (if available) ────────────
            # _pending_user_message_ts is set by _handle_chat_start and
            # surfaces the time when the user submitted the message.
            _user_ts = getattr(s, '_pending_user_message_ts', None)
            if _user_ts:
                _all_message_ts.append(_user_ts)
                # Keep _pending_user_message_ts on the session — reconnect
                # during streaming needs it via /api/session.  It will be
                # overwritten by the next _handle_chat_start call.

            # Throttle: emit metering events at most every 100 ms so the TPS label
            # feels live during fast token streams without flooding the SSE channel.
            _metering_last_emit = [time.monotonic() - 1]  # fire immediately on first token

            def _append_reasoning_text(text):
                nonlocal _reasoning_text
                _reasoning_text += str(text)

            def _emit_metering():
                now = time.monotonic()
                if now - _metering_last_emit[0] < 0.1:
                    return
                _metering_last_emit[0] = now
                stats = meter().get_stats()
                stats['session_id'] = stream_id
                put('metering', stats)

            def on_token(text):
                try:
                    nonlocal _first_output_logged, _text_token_logged
                    nonlocal _message_started, _all_message_ts
                    nonlocal _text_emitted_this_turn, _on_token_turn_id
                    if text is None:
                        # ── End-of-stream sentinel ────────────────────
                        # The SDK calls stream_delta_callback(None) once
                        # per assistant turn, AFTER the model response
                        # and BEFORE tool execution, for ALL turns with
                        # tool calls — including tool-only turns where
                        # no real tokens were emitted.  This is the most
                        # reliable turn-boundary signal.
                        nonlocal _turn_id, _tool_batch_id
                        _turn_id += 1
                        if not _text_emitted_this_turn:
                            # Tool-only turn: no token/reasoning was
                            # emitted → reset so the first tool.started
                            # emits message_start.
                            _message_started = False
                        _text_emitted_this_turn = False  # reset for tool batch
                        return
                    # First token of a new turn: _on_token_turn_id
                    # hasn't caught up with _turn_id yet.
                    if _on_token_turn_id != _turn_id:
                        _on_token_turn_id = _turn_id
                        _message_started = False
                    if not _message_started:
                        _message_started = True
                        _text_emitted_this_turn = True
                        _ts = time.time()
                        _all_message_ts.append(_ts)
                        put('message_start', {'ts': _ts})
                    # One-shot observability (issue #8): [ttft] measures time
                    # to the first LLM output of ANY kind (text, reasoning, or
                    # tool call) — matching what the user perceives as "the
                    # reply started". [first-text] separately tracks when the
                    # first visible text token arrived, which lags [ttft] by
                    # any reasoning/tool turns the model ran first.
                    if not _first_output_logged:
                        _first_output_logged = True
                        logger.info('[ttft] stream=%s first output (text) after %.1fs',
                                    stream_id[:8], time.monotonic() - _stream_t0)
                    if not _text_token_logged:
                        _text_token_logged = True
                        logger.info('[first-text] stream=%s first text token after %.1fs',
                                    stream_id[:8], time.monotonic() - _stream_t0)
                    # Accumulate partial text so cancel_stream() can persist it (#893)
                    if stream_id in STREAM_PARTIAL_TEXT:
                        STREAM_PARTIAL_TEXT[stream_id] += str(text)
                    put('token', {'text': text})
                    # Update global throughput meter
                    meter().record_token(stream_id, len(STREAM_PARTIAL_TEXT[stream_id]))
                    _emit_metering()
                except Exception:
                    logger.warning(
                        "on_token callback failed for session=%s",
                        session_id, exc_info=True,
                    )

            # For streaming chat, invoked when reasoning token is arrived.
            def on_reasoning(text):
                try:
                    nonlocal _first_output_logged
                    nonlocal _message_started, _all_message_ts
                    nonlocal _text_emitted_this_turn, _on_token_turn_id
                    if text is None:
                        return
                    # reasoning=none: SDK final response omits reasoning_content,
                    # but DeepSeek still emits reasoning_content delta chunks that
                    # mirror the assistant text.  Suppress them so no spurious
                    # reasoning is pushed via SSE or persisted to the session.
                    if _reasoning_config and _reasoning_config.get("enabled") is False:
                        return
                    # First reasoning token of a new turn — same logic as on_token.
                    if _on_token_turn_id != _turn_id:
                        _on_token_turn_id = _turn_id
                        _message_started = False
                    if not _message_started:
                        _message_started = True
                        _text_emitted_this_turn = True
                        _ts = time.time()
                        _all_message_ts.append(_ts)
                        put('message_start', {'ts': _ts})
                    # First LLM output of the stream — counts for [ttft] even
                    # though it is reasoning rather than visible text.
                    if not _first_output_logged:
                        _first_output_logged = True
                        logger.info('[ttft] stream=%s first output (reasoning) after %.1fs',
                                    stream_id[:8], time.monotonic() - _stream_t0)
                    _append_reasoning_text(text)
                    put('reasoning', {'text': str(text)})
                    # Track reasoning tokens in the meter so TPS reflects all AI output
                    meter().record_reasoning(stream_id, len(_reasoning_text))
                    _emit_metering()
                except Exception:
                    logger.warning(
                        "on_reasoning callback failed for session=%s",
                        session_id, exc_info=True,
                    )

            # Pre-initialise the activity counter here so on_tool (which
            # closes over it) never captures an unbound name even if this
            # block is reordered later (Issue #765).
            _checkpoint_activity = [0]

            def on_tool(*cb_args, **cb_kwargs):
                nonlocal _first_output_logged
                nonlocal _message_started, _all_message_ts
                nonlocal _turn_id, _text_emitted_this_turn, _tool_batch_id
                event_type = None
                name = None
                preview = None
                args = None

                if len(cb_args) >= 4:
                    event_type, name, preview, args = cb_args[:4]
                elif len(cb_args) == 3:
                    name, preview, args = cb_args
                    event_type = 'tool.started'
                elif len(cb_args) == 2:
                    event_type, name = cb_args
                elif len(cb_args) == 1:
                    name = cb_args[0]
                    event_type = 'tool.started'

                # When streaming chat is finished, hermes agent would extract total reasoning text (at most 500 charactors) and push them here.
                # The content of on_tool/on_token/on_reasoning maybe same.
                if event_type in ('reasoning.available', '_thinking'):
                    reason_text = preview if event_type == 'reasoning.available' else name
                    # _thinking fires for text-producing turns (content
                    # non-empty).  Turn-boundary tracking is now handled
                    # by on_token(None) which fires unconditionally for
                    # ALL turns with tool calls.
                    if reason_text and not (_reasoning_config and _reasoning_config.get("enabled") is False):
                        # Insert separator at cross-source boundary (streaming → post-hoc summary)
                        if _reasoning_text:
                            _reasoning_text += f"\n{_REASONING_SEP_MARK}\n"
                        _append_reasoning_text(reason_text)
                        put('reasoning', {'text': str(reason_text)})
                        meter().record_reasoning(stream_id, len(_reasoning_text))
                        _emit_metering()
                    return

                # ── Subagent events: route to child agent's independent stream ──
                # The delegate_tool relays child agent events to the parent's
                # tool_progress_callback. We create an independent ReplayableStream
                # for each child agent so the frontend can subscribe directly.
                # Track active tool per child stream so we can emit tool_complete
                # when a new tool starts or the child finishes (hermes-agent SDK
                # only sends subagent.tool, not subagent.tool_complete).
                if not hasattr(_run_agent_streaming, '_active_child_tools'):
                    _run_agent_streaming._active_child_tools = {}
                _active_child_tools = _run_agent_streaming._active_child_tools

                if event_type and event_type.startswith('subagent.'):
                    args_snap_subagent = {}
                    if isinstance(args, dict):
                        for k, v in list(args.items())[:4]:
                            s2 = str(v)
                            args_snap_subagent[k] = s2[:120] + ('...' if len(s2) > 120 else '')
                    # Log subagent events for debugging
                    child_sid = cb_kwargs.get('child_session_id', 'unknown')
                    print(f'[webui] subagent event: type={event_type} child={child_sid} session={session_id}', flush=True)

                    # Remember which SDK subagent controls this child so a
                    # single child can be interrupted later (issue #121
                    # follow-up).  The relay carries both ids on every
                    # child event; `subagent.start` is the earliest one the
                    # SDK actually forwards to us -- `subagent.spawn_requested`
                    # is dropped by the SDK's own event normalisation, so it
                    # never reaches this callback.
                    _sub_id = cb_kwargs.get('subagent_id')
                    if _sub_id and child_sid != 'unknown':
                        record_child_subagent(child_sid, str(_sub_id))

                    # ── Create child stream on subagent.start ──
                    if event_type == 'subagent.start':
                        from app.api.models import Session as _Session, LOCK as _MODELS_LOCK, SESSIONS as _SESSIONS, _notify_session_event as _notify
                        goal = cb_kwargs.get('goal', '')

                        # Try to load real session from state.db (get_session
                        # triggers upsert_session notify if found).
                        _child_session = _get_or_stub_session(child_sid)

                        # If not in state.db yet, create a placeholder so the
                        # frontend can show the subagent in the sidebar immediately.
                        if not isinstance(_child_session, _Session):
                            _child_session = _Session(
                                session_id=child_sid,
                                title=goal[:80] or 'Subagent Task',
                                parent_session_id=session_id,
                            )
                            _child_session._is_placeholder = True
                            _child_session.source_tag = 'subagent'
                            _child_session.is_subagent_session = True
                            # Seed user message so the frontend can load it
                            # via HTTP when begin_stream triggers startSessionStream.
                            _child_session.messages = [{
                                'role': 'user',
                                'content': goal,
                                'timestamp': time.time(),
                            }]
                            with _MODELS_LOCK:
                                _SESSIONS[child_sid] = _child_session
                                _SESSIONS.move_to_end(child_sid)
                            _notify('upsert_session', _child_session)

                        # Create stream (triggers begin_stream notify)
                        stream_manager.begin_stream(_child_session)

                        # Update parent session's delegate children count
                        # AFTER begin_stream so the child's stream is active
                        with _MODELS_LOCK:
                            _parent = _SESSIONS.get(session_id)
                        if _parent:
                            # Count delegate children for this parent
                            _delegate_count = sum(
                                1 for s in _SESSIONS.values()
                                if getattr(s, 'parent_session_id', None) == session_id
                                and getattr(s, 'is_subagent_session', False)
                            )
                            # Count running children (those with active streams)
                            _active_ids = set(stream_manager.get_active_session_ids())
                            _running_count = sum(
                                1 for s in _SESSIONS.values()
                                if getattr(s, 'parent_session_id', None) == session_id
                                and getattr(s, 'is_subagent_session', False)
                                and s.session_id in _active_ids
                            )
                            _parent._delegate_children_count = _delegate_count
                            _parent._has_delegate_children = _delegate_count > 0
                            _parent._delegate_running_count = _running_count
                            _notify('upsert_session', _parent)

                        # Notify parent stream (for UI: subagent_start event)
                        put('subagent_start', {
                            'child_session_id': child_sid,
                            'subagent_id': cb_kwargs.get('subagent_id'),
                            'task_index': cb_kwargs.get('task_index'),
                            'goal': goal,
                        })

                    # ── Route event to child's stream ──
                    child_stream = stream_manager.get_stream(child_sid)
                    if child_stream:
                        def _finish_active_child_tool():
                            """Emit tool_complete for the currently active child tool, if any."""
                            active = _active_child_tools.pop(child_sid, None)
                            if active:
                                duration = time.time() - active['start_ts']
                                child_stream.put('tool_complete', {
                                    'event_type': 'tool.completed',
                                    'name': active['name'],
                                    'tid': active['tid'],
                                    'output': '',
                                    'preview': '',
                                    'duration': duration,
                                    'is_error': False,
                                })

                        # Map subagent.* events to standard event types for child stream
                        if event_type == 'subagent.text':
                            _finish_active_child_tool()
                            child_stream.put('token', {'text': preview or ''})
                        elif event_type == 'subagent.thinking':
                            child_stream.put('reasoning', {'text': preview or ''})
                        elif event_type == 'subagent.tool':
                            # Finish previous tool before starting a new one
                            _finish_active_child_tool()
                            tid = f"tool-{name}-{int(time.time() * 1000)}"
                            _active_child_tools[child_sid] = {
                                'tid': tid, 'name': name, 'start_ts': time.time(),
                            }
                            child_stream.put('message_start', {'ts': time.time()})
                            child_stream.put('tool', {
                                'event_type': 'tool.started',
                                'name': name,
                                'tid': tid,
                                'preview': preview or '',
                                'args': args_snap_subagent,
                                'ts': time.time(),
                            })
                        elif event_type == 'subagent.start':
                            child_stream.put('message_start', {'ts': time.time()})
                        elif event_type == 'subagent.complete':
                            _finish_active_child_tool()
                            # The SDK labels a child "completed" whenever the
                            # summary is non-empty — including an API-retry
                            # exhaustion message ("API call failed after N
                            # retries: ..."). Re-derive the status from the
                            # summary so the frontend never renders a dead
                            # child as a success (issue: subagent timeout
                            # hardening).
                            _sc_summary = str(
                                cb_kwargs.get('summary') or cb_kwargs.get('preview') or ''
                            )
                            _sc_status = effective_subagent_status(
                                cb_kwargs.get('status', 'completed'), _sc_summary
                            )
                            _done_payload = {'status': _sc_status}
                            if _sc_summary:
                                _done_payload['summary'] = _sc_summary[:300]
                            child_stream.put('done', _done_payload)
                            # Defer end_stream until the child agent has finished
                            # writing all messages to state.db. The agent's close()
                            # method sets ended_at after the final message is saved.
                            # We poll state.db in a background thread to detect this.
                            _deferred_end_stream(child_sid)
                        else:
                            # Forward other subagent events as-is
                            child_stream.put('subagent', {
                                'event_type': event_type,
                                'subagent_id': cb_kwargs.get('subagent_id'),
                                'child_session_id': child_sid,
                                'task_index': cb_kwargs.get('task_index'),
                                'goal': cb_kwargs.get('goal'),
                                'preview': preview or name or '',
                                'status': cb_kwargs.get('status'),
                                'tool_name': name,
                                'args': args_snap_subagent,
                                'model': cb_kwargs.get('model'),
                                'depth': cb_kwargs.get('depth'),
                                'tool_count': cb_kwargs.get('tool_count'),
                            })

                    return

                args_snap = {}
                if isinstance(args, dict):
                    for k, v in list(args.items())[:4]:
                        s2 = str(v)
                        args_snap[k] = s2[:120] + ('...' if len(s2) > 120 else '')

                if event_type in (None, 'tool.started'):
                    # ── Unified message_start: every sub-turn (text or tool)
                    #     emits message_start before the first event so the
                    #     frontend always has an assistant row to anchor to.
                    #
                    #     Turn-boundary (including tool-only detection) is
                    #     handled by on_token(None).  Here we only need
                    #     same-batch dedup via _tool_batch_id.
                    #
                    #     Each tool message now carries its own independent
                    #     timestamp (ts field in the tool SSE event) so that
                    #     tool messages get distinct timestamp__webui values
                    #     instead of inheriting the assistant's timestamp.
                    if _tool_batch_id != _turn_id:
                        _tool_batch_id = _turn_id
                    if not _message_started:
                        _message_started = True
                        _ts = time.time()
                        _all_message_ts.append(_ts)
                        put('message_start', {'ts': _ts})
                    # A tool call is LLM output too — counts for [ttft].
                    if not _first_output_logged:
                        _first_output_logged = True
                        logger.info('[ttft] stream=%s first output (tool:%s) after %.1fs',
                                    stream_id[:8], name, time.monotonic() - _stream_t0)
                    # Generate a unique tid for this tool call
                    tid = f"tool-{name}-{int(time.time() * 1000)}-{len(_live_tool_calls)}"
                    _live_tool_calls.append({
                        'name': name,
                        'tid': tid,  # Store tid for later matching in tool.completed
                        'args': args if isinstance(args, dict) else {},
                    })
                    # ── Tool message's own timestamp ──────────────────
                    # Collect a per-message timestamp so each tool message
                    # gets a distinct timestamp__webui instead of sharing
                    # the assistant's.  Appended AFTER any message_start ts
                    # so _all_message_ts order matches s.messages order
                    # (assistant msg before tool msg).
                    _tool_ts = time.time()
                    _all_message_ts.append(_tool_ts)
                    put('tool', {
                        'event_type': event_type or 'tool.started',
                        'name': name,
                        'tid': tid,  # Include tid in the event for frontend
                        'preview': preview,
                        'args': args_snap,
                        'ts': _tool_ts,  # tool message's own timestamp for frontend
                    })
                    # ── CLI tool visualization (non-blocking, try/except) ──
                    try:
                        from app.api.cli_viewer import on_tool_started
                        on_tool_started(session_id, name, args if isinstance(args, dict) else {}, tid)
                    except Exception:
                        pass
                    # Fallback: poll for pending approval in case notify_cb wasn't
                    # registered (e.g. older approval module without gateway support).
                    # Reads the turn's single _sdk_key (bound at the top of
                    # _run_agent_streaming), so it is the same key space the
                    # registration and the HTTP readers use.
                    try:
                        from tools.approval import has_pending as _has_pending, _pending, _lock
                        if _has_pending(_sdk_key):
                            with _lock:
                                _stored = _pending.get(_sdk_key, {})
                                if isinstance(_stored, list):
                                    # Queue shape (routes.submit_pending): surface the
                                    # first entry, like the pending endpoint does.
                                    _entry = (_stored[0]
                                              if _stored and isinstance(_stored[0], dict)
                                              else None)
                                    p = dict(_entry) if _entry else {}
                                else:
                                    p = dict(_pending.get(_sdk_key, {}))
                                    _entry = _stored if isinstance(_stored, dict) else None
                                if p:
                                    # Same id on the stored entry and the copy.
                                    p['approval_id'] = _stamp_pending_approval_id(_entry)
                            if p:
                                put('approval', p)
                                _start_approval_giveup_monitor(
                                    q, put, session_id, p, cancel_event)
                    except ImportError:
                        pass
                    return

                if event_type == 'tool.completed':
                    try:
                        tid_for_event = ''  # Initialize tid
                        _todos_for_event = None  # Full todos list for write_todo tool
                        # The SDK passes the tool's actual result via the
                        # `result` kwarg (preview is None for completed events
                        # by SDK design).  Read it before marking the card so
                        # delegate_task results can be sniffed for failures the
                        # SDK labels "completed" (exhausted API retries).
                        _tool_result_raw = cb_kwargs.get('result', preview)
                        _tool_is_error = bool(cb_kwargs.get('is_error', False))
                        if not _tool_is_error and name == 'delegate_task':
                            _tool_is_error = delegate_result_is_error(_tool_result_raw)
                        for live_tc in reversed(_live_tool_calls):
                            if live_tc.get('done'):
                                continue
                            if not name or live_tc.get('name') == name:
                                live_tc['done'] = True
                                live_tc['duration'] = cb_kwargs.get('duration')
                                live_tc['is_error'] = _tool_is_error
                                # Extract tid to include in the event for frontend tracking
                                tid_for_event = live_tc.get('tid', '')
                                # For todo (write_todo): extract full (untruncated) todos list from args
                                if name in ('write_todo', 'todo'):
                                    _tc_args = live_tc.get('args', {})
                                    if isinstance(_tc_args, dict) and isinstance(_tc_args.get('todos'), list):
                                        _todos_for_event = _tc_args['todos']
                                break
                        # Signal the checkpoint thread that new work has completed (Issue #765).
                        # Each completed tool call is a meaningful unit of progress worth persisting.
                        _checkpoint_activity[0] += 1
                        _tool_output, _tool_output_truncated = _truncate_tool_output(_tool_result_raw)
                        _tool_complete_payload = {
                            'event_type': event_type,
                            'name': name,
                            'tid': tid_for_event,  # Include tid for frontend to match tool message
                            'output': _tool_output,
                            'preview': preview,
                            'args': args_snap,
                            'duration': cb_kwargs.get('duration'),
                            'is_error': _tool_is_error,
                        }
                        if _todos_for_event is not None:
                            _tool_complete_payload['todos'] = _todos_for_event
                        if _tool_output_truncated:
                            _tool_complete_payload['output_truncated'] = True
                        put('tool_complete', _tool_complete_payload)
                        # ── CLI tool visualization (non-blocking, try/except) ──
                        try:
                            from app.api.cli_viewer import on_tool_completed
                            on_tool_completed(
                                session_id, name, tid_for_event, preview,
                                cb_kwargs.get('duration'), _tool_is_error,
                            )
                        except Exception:
                            pass
                        # message_started is no longer reset here — the turn-boundary
                        # tracking (_turn_id counter) handles multi-tool sub-turn
                        # detection without creating spurious assistant rows.
                    except Exception:
                        logger.warning(
                            "on_tool tool_completed callback failed for session=%s name=%s",
                            session_id, name, exc_info=True,
                        )
                    return

            _AIAgent = _get_ai_agent()
            if _AIAgent is None:
                raise ImportError("AIAgent not available -- check that hermes-agent is on sys.path")
        
            # Initialize SessionDB so session_search works in WebUI sessions
            _session_db = None
            try:
                from hermes_state import SessionDB
                _session_db = SessionDB()
            except Exception as _db_err:
                print(f"[webui] WARNING: SessionDB init failed — session_search will be unavailable: {_db_err}", flush=True)
            resolved_model, resolved_provider, resolved_base_url = resolve_model_provider(model)

            # Resolve API key via Hermes runtime provider (matches gateway behaviour).
            # Pass the resolved provider so non-default providers get their own
            # credentials. resolve_runtime_for_provider also translates gateway
            # variants (e.g. xiaomi-token-plan → xiaomi + explicit key/base_url).
            resolved_api_key = None
            try:
                from app.api.config import resolve_runtime_for_provider
                _rt, resolved_provider, resolved_base_url = resolve_runtime_for_provider(
                    resolved_provider, resolved_base_url
                )
                resolved_api_key = _rt.get("api_key")
                if not resolved_provider:
                    resolved_provider = _rt.get("provider")
                if not resolved_base_url:
                    resolved_base_url = _rt.get("base_url")
            except Exception as _e:
                print(f"[webui] WARNING: resolve_runtime_provider failed: {_e}", flush=True)

            # Read per-profile config at call time (not module-level snapshot)
            from app.api.config import get_config as _get_config
            _cfg = _get_config()

            # Per-profile toolsets — use _resolve_cli_toolsets() so MCP
            # server toolsets are included, matching native CLI behaviour.
            from app.api.config import _resolve_cli_toolsets
            _toolsets = _resolve_cli_toolsets(_cfg)

            # Fallback model from profile config (e.g. for rate-limit recovery)
            _fallback = _cfg.get('fallback_model') or None
            if _fallback:
                # Resolve the fallback through our provider logic too
                fb_model = _fallback.get('model', '')
                fb_provider = _fallback.get('provider', '')
                fb_base_url = _fallback.get('base_url')
                _fallback_resolved = {
                    'model': fb_model,
                    'provider': fb_provider,
                    'base_url': fb_base_url,
                }
            else:
                _fallback_resolved = None

            # Build kwargs defensively — guard newer params so the WebUI
            # degrades gracefully when run against an older hermes-agent build.
            # (fixes: TypeError: AIAgent.__init__() got an unexpected keyword
            # argument 'credential_pool' — issue #772)
            import inspect as _inspect
            _agent_params = set(_inspect.signature(_AIAgent.__init__).parameters)

            # Per-session reasoning effort: read from session first (new behaviour),
            # fall back to global config.yaml for backward compatibility.
            # When both are absent, pass None → agent uses its default.
            try:
                from app.api.config import parse_reasoning_effort as _parse_reff
                _effort_raw = getattr(s, 'reasoning_effort', None)
                if _effort_raw is None:
                    # Fall back to global config.yaml (CLI-parity / old sessions)
                    _effort_cfg = _cfg.cfg.get('agent', {}) if isinstance(_cfg.cfg, dict) else {}
                    _effort_raw = _effort_cfg.get('reasoning_effort') if isinstance(_effort_cfg, dict) else None
                _reasoning_config = _parse_reff(_effort_raw)
            except Exception:
                _reasoning_config = None

            # Per-session service tier (fast mode): read from session,
            # resolve provider-appropriate request_overrides.
            _service_tier = None
            _request_overrides = None
            try:
                _service_tier = getattr(s, 'service_tier', None) or None
                if _service_tier == "priority":
                    from hermes_cli.models import resolve_fast_mode_overrides
                    _request_overrides = resolve_fast_mode_overrides(resolved_model)
            except Exception:
                _service_tier = None
                _request_overrides = None

            _agent_kwargs = dict(
                model=resolved_model,
                provider=resolved_provider,
                base_url=resolved_base_url,
                api_key=resolved_api_key,
                # Identify browser-originated sessions as WebUI so Hermes Agent
                # does not inject CLI-specific terminal/output guidance.
                platform='webui',
                quiet_mode=True,
                enabled_toolsets=_toolsets,
                fallback_model=_fallback_resolved,
                session_id=session_id,
                session_db=_session_db,
                stream_delta_callback=on_token,
                reasoning_callback=on_reasoning,
                tool_progress_callback=on_tool,
                clarify_callback=(
                    lambda question, choices: _clarify_callback_impl(
                        question, choices, session_id, cancel_event, put
                    )
                ),
            )
            # reasoning_config has been an AIAgent param for several releases,
            # but guard defensively to avoid TypeError on an older agent build.
            if 'reasoning_config' in _agent_params and _reasoning_config is not None:
                _agent_kwargs['reasoning_config'] = _reasoning_config
            # Params added in newer hermes-agent — skip if not supported
            if 'api_mode' in _agent_params:
                _agent_kwargs['api_mode'] = _rt.get('api_mode')
            if 'acp_command' in _agent_params:
                _agent_kwargs['acp_command'] = _rt.get('command')
            if 'acp_args' in _agent_params:
                _agent_kwargs['acp_args'] = _rt.get('args')
            if 'credential_pool' in _agent_params:
                _agent_kwargs['credential_pool'] = _rt.get('credential_pool')
            if 'service_tier' in _agent_params and _service_tier:
                _agent_kwargs['service_tier'] = _service_tier
            if 'request_overrides' in _agent_params and _request_overrides:
                _agent_kwargs['request_overrides'] = _request_overrides
            # Pin Honcho memory sessions to the stable WebUI session ID.
            # Without this, 'per-session' Honcho strategy creates a new Honcho
            # session on every streaming request because HonchoSessionManager is
            # re-instantiated fresh each turn (#855).
            # Use the proper session_key format for gateway routing so async
            # delegation completion events can be delivered back to the session.
            if 'gateway_session_key' in _agent_params:
                _agent_kwargs['gateway_session_key'] = _sdk_key

            # ── Filesystem checkpoint support ──
            # Read checkpoints config from hermes config.yaml; defaults to disabled.
            _cp_cfg = (_cfg or {}).get('checkpoints', {}) if isinstance(_cfg, dict) else {}
            if 'checkpoints_enabled' in _agent_params:
                _agent_kwargs['checkpoints_enabled'] = _cp_cfg.get('enabled', False)
            if 'checkpoint_max_snapshots' in _agent_params:
                _agent_kwargs['checkpoint_max_snapshots'] = int(_cp_cfg.get('max_snapshots', 20))
            if 'checkpoint_max_total_size_mb' in _agent_params:
                _agent_kwargs['checkpoint_max_total_size_mb'] = int(_cp_cfg.get('max_total_size_mb', 500))
            if 'checkpoint_max_file_size_mb' in _agent_params:
                _agent_kwargs['checkpoint_max_file_size_mb'] = int(_cp_cfg.get('max_file_size_mb', 10))

            # ── Agent cache: reuse across messages in the same session ──
            # Mirrors gateway _agent_cache.  Keeps _user_turn_count alive so
            # injectionFrequency: "first-turn" actually suppresses after turn 1.
            if ephemeral:
                # Join the startup tool-definitions prewarm before paying the
                # cold get_tool_definitions cost — its check_fn gauntlet runs
                # lazy `uv pip install` and vision-provider probes on a cache
                # miss (issue #8).  Bounded wait; on expiry we compute inline
                # as before.  Skipped on cached-agent turns below, which never
                # call get_tool_definitions.
                from app.api.prewarm import wait_for_tool_definitions
                wait_for_tool_definitions()
                agent = _AIAgent(**_agent_kwargs)
                agent.compression_enabled = False  # WebUI manages compression
                # Wire the SDK title callback (see agent/turn_context.py).
                # Per-request context (session_id, put, sessions_get) is bound
                # via partial so the SDK can call back with (title, source).
                agent._on_session_title = partial(
                    _on_session_title,
                    session_id=session_id,
                    put=put,
                    sessions_get=SESSIONS.get,
                )
                logger.debug('[webui] Created ephemeral agent for session %s', session_id)
            else:
                import hashlib as _hashlib
                import json as _json
                from app.api.config import SESSION_AGENT_CACHE, SESSION_AGENT_CACHE_LOCK
                _sig_blob = _json.dumps([
                    resolved_model or '',
                    _hashlib.sha256((resolved_api_key or '').encode()).hexdigest()[:16],
                    resolved_base_url or '',
                    resolved_provider or '',
                    sorted(_toolsets) if _toolsets else [],
                    sorted(getattr(s, 'skills', None) or []),
                    _reasoning_config,
                    _service_tier,
                    _request_overrides,
                ], sort_keys=True)
                _agent_sig = _hashlib.sha256(_sig_blob.encode()).hexdigest()[:16]

                agent = None
                with SESSION_AGENT_CACHE_LOCK:
                    _cached = SESSION_AGENT_CACHE.get(session_id)
                    if _cached and _cached[1] == _agent_sig:
                        agent = _cached[0]
                        logger.debug('[webui] Reusing cached agent for session %s', session_id)

                if agent is not None:
                    # Refresh per-turn callbacks — these close over request-scoped
                    # objects (put queue, cancel_event) that are new each request.
                    agent.stream_delta_callback = _agent_kwargs.get('stream_delta_callback')
                    agent.tool_progress_callback = _agent_kwargs.get('tool_progress_callback')
                    if hasattr(agent, 'reasoning_callback'):
                        agent.reasoning_callback = _agent_kwargs.get('reasoning_callback')
                    if hasattr(agent, 'clarify_callback'):
                        agent.clarify_callback = _agent_kwargs.get('clarify_callback')
                    # Refresh the SDK title callback — same partial as fresh
                    # construction below; required because the bound put() and
                    # session_id are request-scoped (new every turn).
                    agent._on_session_title = partial(
                        _on_session_title,
                        session_id=session_id,
                        put=put,
                        sessions_get=SESSIONS.get,
                    )
                    # Refresh reasoning_config — may have changed per-session between turns
                    if hasattr(agent, 'reasoning_config') and 'reasoning_config' in _agent_kwargs:
                        agent.reasoning_config = _agent_kwargs['reasoning_config']
                    # Refresh service_tier / request_overrides — may have changed via /fast
                    if hasattr(agent, 'service_tier'):
                        agent.service_tier = _service_tier
                    if hasattr(agent, 'request_overrides'):
                        agent.request_overrides = dict(_request_overrides or {})
                    if _session_db is not None:
                        agent._session_db = _session_db
                    if hasattr(agent, '_api_call_count'):
                        agent._api_call_count = 0
                    # Reset interrupt state from a prior cancel so the reused
                    # agent does not think it is still interrupted.
                    if hasattr(agent, '_interrupted'):
                        agent._interrupted = False
                    if hasattr(agent, '_interrupt_message'):
                        agent._interrupt_message = None
                    agent.compression_enabled = False  # WebUI manages compression
                else:
                    # Cache miss — fresh construction runs get_tool_definitions
                    # (cold: every tool's check_fn).  Join the startup prewarm
                    # first (issue #8); bounded, falls through on expiry.
                    from app.api.prewarm import wait_for_tool_definitions
                    wait_for_tool_definitions()
                    agent = _AIAgent(**_agent_kwargs)
                    agent.compression_enabled = False  # WebUI manages compression
                    # Wire the SDK title callback. The SDK reads
                    # ``agent._on_session_title`` via getattr() inside
                    # maybe_auto_title() — see agent/turn_context.py.  Without
                    # this, SDK-generated titles never reach the frontend.
                    agent._on_session_title = partial(
                        _on_session_title,
                        session_id=session_id,
                        put=put,
                        sessions_get=SESSIONS.get,
                    )
                    with SESSION_AGENT_CACHE_LOCK:
                        SESSION_AGENT_CACHE[session_id] = (agent, _agent_sig)
                    logger.debug('[webui] Created new agent for session %s', session_id)

            # Store agent instance for cancel/interrupt propagation
            with STREAMS_LOCK:
                AGENT_INSTANCES[stream_id] = agent
                # If cancel was requested during agent init, interrupt now
                # so _interrupt_requested is set.  The agent proceeds to
                # run_conversation where the main loop detects the flag and
                # breaks — this guarantees s.messages is updated with the
                # user message before the agent thread exits.
                if stream_id in CANCEL_FLAGS and CANCEL_FLAGS[stream_id].is_set():
                    try:
                        agent.interrupt("Cancelled before start")
                    except Exception:
                        pass

            # Prepend workspace context so the agent always knows which directory
            # to use for file operations, regardless of session age or AGENTS.md defaults.
            workspace_ctx = f"[Workspace: {s.workspace}]\n"
            workspace_system_msg = (
                f"Active workspace at session start: {s.workspace}\n"
                "Every user message is prefixed with [Workspace: /absolute/path] indicating the "
                "workspace the user has selected in the web UI at the time they sent that message. "
                "This tag is the single authoritative source of the active workspace and updates "
                "with every message. It overrides any prior workspace mentioned in this system "
                "prompt, memory, or conversation history. Always use the value from the most recent "
                "[Workspace: ...] tag as your default working directory for ALL file operations: "
                "write_file, read_file, search_files, terminal workdir, and patch. "
                "Never fall back to a hardcoded path when this tag is present."
            )
            # Resolve personality prompt from config.yaml agent.personalities
            # (matches hermes-agent CLI behavior — passes via ephemeral_system_prompt)
            _pname = getattr(s, 'personality', None)
            _personality_prompt = _resolve_personality_prompt(_cfg, _pname)
            agent.ephemeral_system_prompt = _personality_prompt
            if _personality_prompt:
                print(
                    f'[webui] session={session_id} personality={_pname} '
                    f'ephemeral_system_prompt={_personality_prompt!r}',
                    flush=True,
                )
            else:
                print(
                    f'[webui] session={session_id} personality=None (default)',
                    flush=True,
                )

            # ── Per-session skill binding: replace <available_skills> block ──
            # When a session has a skills list configured (not None), replace the
            # <available_skills> block in _cached_system_prompt so only the bound
            # skills appear in the model's index.  None = not configured (use
            # full global index); [] = explicitly empty (remove block entirely).
            _session_skills = getattr(s, 'skills', None)
            if _session_skills is not None:
                import re as _re_skills
                # Ensure _cached_system_prompt is built before we modify it
                if agent._cached_system_prompt is None:
                    try:
                        agent._cached_system_prompt = agent._build_system_prompt(workspace_system_msg)
                    except Exception as _sp_err:
                        logger.debug('[webui] _build_system_prompt failed for skill binding: %s', _sp_err)
                if agent._cached_system_prompt:
                    _skills_block_content = _build_session_skills_block(_session_skills)
                    if _skills_block_content:
                        _new_block = f'<available_skills>\n{_skills_block_content}\n</available_skills>'
                        _replaced, _n = _re_skills.subn(
                            r'<available_skills>.*?</available_skills>',
                            _new_block,
                            agent._cached_system_prompt,
                            flags=_re_skills.DOTALL,
                        )
                        if _n > 0:
                            agent._cached_system_prompt = _replaced
                            logger.debug(
                                '[webui] Replaced available_skills for session %s: %s',
                                session_id, _session_skills,
                            )
                    else:
                        # Empty skill list — remove the entire <available_skills> block
                        agent._cached_system_prompt = _re_skills.sub(
                            r'\n*<available_skills>.*?</available_skills>\n*',
                            '\n',
                            agent._cached_system_prompt,
                            flags=_re_skills.DOTALL,
                        )
                        logger.debug(
                            '[webui] Removed available_skills block for session %s (empty skill list)',
                            session_id,
                        )
                    # Write back to SQLite so the filtered version is restored on restart
                    if _session_db is not None:
                        try:
                            _session_db.update_system_prompt(session_id, agent._cached_system_prompt)
                        except Exception as _sdb_err:
                            logger.debug(
                                '[webui] update_system_prompt for skill binding failed: %s', _sdb_err
                            )

            _previous_messages = list(s.messages or [])

            # ── Periodic checkpoint during streaming (Issue #765) ──
            # The agent works on an internal copy of s.messages during run_conversation()
            # so we cannot watch s.messages for growth. Instead, on_tool() increments
            # _checkpoint_activity[0] each time a tool call completes — that is the real
            # signal that progress has been made worth persisting.
            #
            # What gets saved on each checkpoint:
            #   - s.pending_user_message (already written before run starts)
            #   - s.pending_started_at / s.active_stream_id (turn bookkeeping)
            # On a server restart the UI will see a session with a pending message and no
            # response — better than a silent loss of the entire conversation turn.
            # The final s.sync_webui_metadata() at task completion handles the full session update + index.
            # (_checkpoint_stop is pre-initialised at the top of the outer try.)
            # (_checkpoint_activity is already initialised before on_tool().)

            def _periodic_checkpoint():
                last_saved_activity = 0
                while not _checkpoint_stop.wait(15):
                    try:
                        cur = _checkpoint_activity[0]
                        if cur > last_saved_activity:
                            with _agent_lock:
                                s.sync_webui_metadata(skip_index=True)
                            last_saved_activity = cur
                    except Exception as e:
                        logger.debug("Periodic checkpoint save failed: %s", e)

            _checkpoint_stop = threading.Event()
            # Persist the user message BEFORE streaming starts so it's durable even if
            # the server crashes before the first checkpoint fires (every 15s).
            with _agent_lock:
                s.sync_webui_metadata(touch_updated_at=True, skip_index=False)

            _ckpt_thread = threading.Thread(
                target=_periodic_checkpoint, daemon=True,
                name=f"ckpt-{session_id[:8]}",
            )
            _ckpt_thread.start()

            # ── Log full system prompt sent to model ──
            _cached_sp = getattr(agent, '_cached_system_prompt', None) or ''
            _ephemeral_sp = getattr(agent, 'ephemeral_system_prompt', None) or ''
            _full_sp = (_cached_sp + '\n\n' + _ephemeral_sp).strip() if _ephemeral_sp else _cached_sp
            print(
                f'[webui] session={session_id} '
                f'cached_len={len(_cached_sp)} ephemeral_len={len(_ephemeral_sp)} '
                f'full_system_prompt_len={len(_full_sp)}',
                flush=True,
            )
            print(
                f'[webui] session={session_id} '
                f'=== FULL SYSTEM PROMPT ===\n{_full_sp}\n=== END ===',
                flush=True,
            )

            put('phase', {'stage': 'thinking'})

            # [dedup-diagnostic] Log conversation_history being sent to agent
            _sanitized_history = _sanitize_messages_for_api(s.messages)
            _hist_roles = [m.get('role', '?') for m in _sanitized_history]
            _hist_user_count = sum(1 for m in _sanitized_history if m.get('role') == 'user')
            _hist_user_snips = [
                str(m.get('content', ''))[:80] for m in _sanitized_history
                if m.get('role') == 'user'
            ]
            logger.debug(
                "[dedup-diagnostic] run_conversation INPUT | session=%s | "
                "s.messages_count=%d | sanitized_count=%d | roles=%s | "
                "user_count=%d | user_snips=%s | new_user_msg=%r",
                session_id, len(s.messages or []), len(_sanitized_history),
                _hist_roles, _hist_user_count, _hist_user_snips,
                msg_text[:80],
            )
            print(
                f'[dedup] TURN_INPUT session={session_id} '
                f's.msgs={len(s.messages or [])} sanitized={len(_sanitized_history)} '
                f'user_count={_hist_user_count} '
                f'user_snips={_hist_user_snips} '
                f'new_msg={msg_text[:80]!r}',
                flush=True,
            )

            # ── Pre-flight compression ──────────────────────────────────────────
            # Check both message-count and token thresholds before the agent
            # runs.  SDK built-in compression is disabled (compression_enabled
            # = False) so all compression is managed here.  When compression
            # fires we send compressing/compressed SSE events so the frontend
            # can show a transient InfoCard instead of a silent pause.
            from app.api.config import load_settings as _ls_preflight
            from app.api.routes import (
                _estimate_messages_tokens_rough,
                _archive_session_before_compress,
                _persist_compressed_messages,
                _reanchor_last_seen_after_compress,
                _record_auto_compress_quality,
            )
            _settings_preflight = _ls_preflight()
            _msg_threshold = int(str(_settings_preflight.get("auto_compress_threshold", "0") or "0"))
            _token_threshold_pct = float(str(_settings_preflight.get("auto_compress_token_threshold", "0") or "0"))
            _need_compress = False
            _est_tokens = 0

            if _msg_threshold > 0 and len(s.messages) >= _msg_threshold:
                _need_compress = True
            elif _token_threshold_pct > 0:
                _ctx_len = getattr(agent.context_compressor, 'context_length', 0) or 0
                _est_tokens = _estimate_messages_tokens_rough(_sanitized_history)
                if _ctx_len > 0 and _est_tokens >= int(_ctx_len * _token_threshold_pct):
                    _need_compress = True

            if _need_compress and not getattr(s, 'auto_compress_disabled', False):
                _reason_parts = []
                if _msg_threshold > 0 and len(s.messages) >= _msg_threshold:
                    _reason_parts.append(f'{len(s.messages)} messages ≥ {_msg_threshold}')
                elif _token_threshold_pct > 0:
                    _reason_parts.append(f'tokens ≥ {int(_token_threshold_pct * 100)}% of context')
                _reason = ', '.join(_reason_parts) if _reason_parts else 'threshold reached'
                try:
                    put('compressing', {
                        'message': '正在压缩上下文...',
                        'reason': _reason,
                        'msg_count': len(s.messages),
                        'msg_threshold': _msg_threshold,
                        'token_threshold_pct': _token_threshold_pct,
                    })
                except Exception:
                    pass

                if not _est_tokens:
                    _est_tokens = _estimate_messages_tokens_rough(_sanitized_history)
                _msg_before = len(_sanitized_history)
                try:
                    _compressed = agent.context_compressor.compress(
                        _sanitized_history, current_tokens=_est_tokens,
                    )
                except Exception:
                    _compressed = None
                # "compressed" event semantics = "the compression attempt has
                # finished", NOT "compression actually shrank the history".
                # compress() returns the *same* list unchanged when there is
                # nothing to compress (too few messages, no compressable window,
                # or summary failure with abort_on_summary_failure), and can even
                # return an equal-length list when only one turn is summarised.
                # We must still emit `compressed` so the frontend always
                # dismisses the "compressing" spinner InfoCard.
                _effective = (
                    bool(_compressed)
                    and _compressed is not _sanitized_history
                    and len(_compressed) < _msg_before
                )
                if _effective:
                    try:
                        _archive_session_before_compress(s)
                    except Exception:
                        pass
                    s.messages = _compressed
                    _sanitized_history = _compressed
                    _distribute_inline_reasoning(s.messages)
                    s.tool_calls = []
                    s.last_compression_time = time.time()
                    # Re-anchor the seen watermark to the compressed count so
                    # the unread badge stays correct for this turn's new messages.
                    _reanchor_last_seen_after_compress(s)
                    # Persist now (before run_conversation) so loadSession
                    # returns the compressed list even after server restart.
                    # The current user message is persisted by the SDK
                    # (run_conversation's persist_user_message), not here —
                    # writing it here would double-persist it.
                    _persist_compressed_messages(s)

                _msg_after = len(_compressed) if _compressed else _msg_before
                _approx_tokens_after = (
                    sum(
                        len(str(m.get('content', ''))) for m in _compressed
                        if isinstance(m, dict)
                    ) // 4 if _compressed else _est_tokens
                )
                try:
                    put('compressed', {
                        'message': 'Context auto-compressed to continue the conversation',
                        'effective': _effective,
                        'saved_messages': _msg_before - _msg_after if _effective else 0,
                        'approx_tokens_before': _est_tokens,
                        'approx_tokens_after': _approx_tokens_after,
                    })
                except Exception:
                    pass
                print(
                    f'[preflight-compress] session={session_id} '
                    f'messages {_msg_before}→{_msg_after} '
                    f'effective={_effective} '
                    f'tokens_approx {_est_tokens}→{_approx_tokens_after}',
                    flush=True,
                )

                # ── Quality tracking ───────────────────────────────────
                # Feed the compression outcome into the auto-compress quality
                # gate so repeated ineffective compressions eventually disable
                # auto-compress (same logic as _auto_compress_session).  When
                # _compressed is None (compress raised), _msg_after == _msg_before
                # → ratio 1.0 → counted as one poor attempt.
                _record_auto_compress_quality(s, _msg_before, _msg_after)
                try:
                    s.sync_webui_metadata()
                except Exception:
                    pass

            result = agent.run_conversation(
                user_message=workspace_ctx + msg_text,
                system_message=workspace_system_msg,
                conversation_history=_sanitized_history,
                task_id=session_id,
                persist_user_message=msg_text,
            )
            # ── Skill command: attach original_content to user message for clean display ──
            _pending_original = getattr(s, '_pending_original_message', None)
            if _pending_original:
                # Only clear on normal completion; cancel_stream needs it.
                if not cancel_event.is_set():
                    s._pending_original_message = None
                for _m in reversed(result.get('messages') or []):
                    if isinstance(_m, dict) and _m.get('role') == 'user':
                        _m['original_content__webui'] = _pending_original
                        break
            # ── Diagnostic: always print run_conversation result summary ──
            _diag_msgs = result.get('messages') or [] if isinstance(result, dict) else []
            _diag_roles = [m.get('role') for m in _diag_msgs if isinstance(m, dict)]
            print(
                f'[webui] run_conversation done session={session_id}'
                f' | result_type={type(result).__name__}'
                f' | result_error={result.get("error") if isinstance(result, dict) else "N/A"!r}'
                f' | msg_roles={_diag_roles}'
                f' | agent._last_error={getattr(agent, "_last_error", "ATTR_MISSING")!r}',
                flush=True,
            )
            # ── Ephemeral mode (/btw): deliver answer, skip persistence, cleanup ──
            if ephemeral:
                _answer = ''
                for _m in reversed(result.get('messages') or []):
                    if isinstance(_m, dict) and _m.get('role') == 'assistant':
                        _answer = str(_m.get('content', ''))
                        break
                put('done', {
                    'session': {'session_id': session_id, 'messages': result.get('messages', [])},
                    'usage': {'input_tokens': 0, 'output_tokens': 0},
                    'ephemeral': True,
                    'answer': _answer,
                })
                if _checkpoint_stop is not None:
                    _checkpoint_stop.set()
                try:
                    import pathlib
                    pathlib.Path(s.path).unlink(missing_ok=True)
                except Exception:
                    pass
                return  # skip all normal persistence for ephemeral sessions
            if _checkpoint_stop is not None:
                _checkpoint_stop.set()
            if _ckpt_thread is not None:
                _ckpt_thread.join(timeout=15)
            with _agent_lock:
                # The agent returns per-message reasoning_content (API-native).
                # Copy it to reasoning (WebUI display field).
                _agent_msgs = result.get('messages') or s.messages
                for _m in _agent_msgs:
                    if isinstance(_m, dict) and _m.get('role') == 'assistant':
                        _rc = _m.get('reasoning_content')
                        if isinstance(_rc, str) and _rc.strip() and not _m.get('reasoning'):
                            _m['reasoning'] = _rc.strip()

                # [dedup-diagnostic] Log s.messages assignment
                _prev_msg_count = len(s.messages or [])
                _result_roles = [m.get('role', '?') for m in (_agent_msgs or [])]
                _result_user_count = sum(1 for m in (_agent_msgs or []) if m.get('role') == 'user')
                logger.debug(
                    "[dedup-diagnostic] s.messages = result['messages'] | session=%s | "
                    "cancelled=%s | prev_msg_count=%d | result_count=%d result_roles=%s | "
                    "result_user_count=%d",
                    session_id, cancel_event.is_set(),
                    _prev_msg_count, len(_agent_msgs or []), _result_roles,
                    _result_user_count,
                )
                print(
                    f'[dedup] s.messages=result session={session_id} '
                    f'cancelled={cancel_event.is_set()} '
                    f'prev_msgs={_prev_msg_count} '
                    f'result_msgs={len(_agent_msgs or [])} result_roles={_result_roles}',
                    flush=True,
                )

                # When cancelled, cancel_stream handles the final s.messages
                # state (DB reload + post-processing).  Preserve whatever
                # cancel_stream set up instead of overwriting.
                if not cancel_event.is_set():
                    s.messages = _agent_msgs

                # Save collected timestamps so cancel_stream can use them
                # (they would otherwise be lost when this function returns).
                s._all_message_ts = _all_message_ts

                # ── Step 1: post-process agent result ────────────────────
                # The stamping boundary must be the turn's own user message in
                # the returned list, not ``len(s.messages)``: the sanitized
                # history the agent received can be shorter (consecutive user
                # rows merged, orphaned tool rows dropped), so the pre-run
                # length overshoots and shifts timestamps onto wrong messages.
                # On cancel the list being post-processed is still the cached
                # session list, so keep the positional boundary there.
                _stamp_start_idx = _prev_msg_count
                if not cancel_event.is_set():
                    _stamp_start_idx = _new_turn_start_index(
                        s.messages, msg_text, _prev_msg_count,
                    )
                _postprocess_messages(
                    s.messages,
                    start_idx=_stamp_start_idx,
                    msg_text=msg_text,
                    attachments=attachments,
                    all_message_ts=_all_message_ts,
                    reasoning_text=_reasoning_text,
                )

                # ── Detect silent agent failure (no assistant reply produced) ──
                # When the agent catches an auth/network error internally it may return
                # an empty final_response without raising — the stream would end with
                # a done event containing zero assistant messages, leaving the user with
                # no feedback. Emit an apperror so the client shows an inline error.
                #
                # IMPORTANT: check only messages AFTER the last user message in the
                # result, not the entire history. The history already contains assistant
                # messages from previous turns; we need to know if the CURRENT turn
                # produced a new assistant reply.
                _result_messages = result.get('messages') or []
                # Find the index of the last user message in the result
                _last_user_idx = -1
                for _idx, _m in enumerate(_result_messages):
                    if isinstance(_m, dict) and _m.get('role') == 'user':
                        _last_user_idx = _idx
                # Check if there's any non-empty assistant message after the last user message
                _assistant_added = any(
                    m.get('role') == 'assistant' and str(m.get('content') or '').strip()
                    for m in _result_messages[_last_user_idx + 1:]
                ) if _last_user_idx >= 0 else any(
                    m.get('role') == 'assistant' and str(m.get('content') or '').strip()
                    for m in _result_messages
                )
                # _text_token_logged tracks whether on_token() streamed any text.
                # Skip the no-response error when the stream was cancelled — the agent
                # may have been interrupted before producing any output, which is expected.
                if cancel_event.is_set():
                    put('cancel', {'message': 'Cancelled by user'})
                elif not _assistant_added and not _text_token_logged:
                    # Extract error from multiple possible locations in the result dict.
                    # hermes-agent stores errors in 'error', 'failed', or 'final_response'.
                    _result_error = ''
                    if isinstance(result, dict):
                        _result_error = (
                            str(result.get('error') or '')
                            or str(result.get('final_response') or '')
                            or str(result.get('failed') or '')
                        )
                    _last_err = getattr(agent, '_last_error', None) or _result_error or ''
                    _err_str = str(_last_err) if _last_err else _result_error
                    # For exceptions with no message (e.g. bare AssertionError), include
                    # the exception type and traceback snippet so users see something useful.
                    if _last_err and not _err_str:
                        _err_str = type(_last_err).__name__
                    # Always print diagnostic info — even when _last_err is None,
                    # the result dict may contain useful context.
                    import traceback as _tb_mod
                    _tb_info = ''.join(_tb_mod.format_exception(type(_last_err), _last_err, _last_err.__traceback__)) if isinstance(_last_err, Exception) else ''
                    print(
                        f'[webui] silent agent failure for session {session_id}'
                        f' | type={type(_last_err).__name__ if _last_err else "None"!r}'
                        f' | err={str(_last_err)!r}'
                        f' | result_keys={list(result.keys()) if isinstance(result, dict) else type(result).__name__}'
                        f' | result_error={result.get("error") if isinstance(result, dict) else ""!r}'
                        f' | messages_count={len(result.get("messages") or []) if isinstance(result, dict) else 0}'
                        + (('\n' + _tb_info) if _tb_info else ''),
                        flush=True,
                    )
                    _err_lower = _err_str.lower()
                    # Billing verdicts from the SDK carry
                    # failure_reason='billing' — trust them even when the
                    # provider wording is not in the pattern list (issue #38).
                    _is_missing_key = _is_missing_key_error(_err_str)
                    _is_quota = (
                        not _is_missing_key and (
                            _is_quota_error(_err_str)
                            or (
                                isinstance(result, dict)
                                and str(result.get('failure_reason') or '').lower() == 'billing'
                            )
                        )
                    )
                    _is_auth = (
                        not _is_quota and (
                            '401' in _err_str
                            or (_last_err and 'AuthenticationError' in type(_last_err).__name__)
                            or 'authentication' in _err_lower
                            or 'unauthorized' in _err_lower
                            or 'invalid api key' in _err_lower
                            or 'invalid_api_key' in _err_lower
                        )
                    )
                    _is_timeout = (
                        not _is_quota and not _is_auth and (
                            'timed out' in _err_lower
                            or 'timeout' in _err_lower
                            or 'api request returned none' in _err_lower
                            or 'returned none after all retries' in _err_lower
                        )
                    )
                    if _is_missing_key:
                        _err_label, _err_str, _err_hint = _missing_key_wording(
                            runs_configured_default
                        )
                        _err_type = 'model_unavailable'
                        # Replace the SDK's config.yaml/env-var detail with a
                        # user-facing message; diagnostics were printed above.
                    elif _is_quota:
                        _err_label = 'Out of credits'
                        _err_type = 'quota_exhausted'
                        _err_hint = 'Your provider account is out of credits. Top up your balance or switch providers via `hermes model`.'
                    elif _is_auth:
                        _err_label = 'Authentication failed'
                        _err_type = 'auth_mismatch'
                        _err_hint = (
                            'The selected model may not be supported by your configured provider or '
                            'your API key is invalid. Run `hermes model` in your terminal to '
                            'update credentials, then restart the WebUI.'
                        )
                    elif _is_timeout:
                        _err_label = 'Request timed out'
                        _err_type = 'timeout'
                        _err_hint = (
                            'The API request timed out after all retries. '
                            'This may be a temporary network issue or the model endpoint is overloaded. '
                            'Please try again in a moment.'
                        )
                    else:
                        _err_label = 'No response received'
                        _err_type = 'no_response'
                        _err_hint = 'Verify your API key is valid and the selected model is available for your account.'
                    # Keep the failed turn's user message in the transcript so
                    # the frontend completion reload does not swallow it (#38).
                    _ensure_failed_user_message(s, msg_text)
                    put('apperror', {
                        'message': _err_str or f'{_err_label}.',
                        'type': _err_type,
                        'hint': _err_hint,
                    })
                    # Also push via notify channel so the frontend receives the
                    # error before end_stream disconnects the replay listener.
                    try:
                        from app.api.notify_stream import notify_stream as _ns
                        _ns.put('apperror', {
                            'session_id': s.session_id,
                            'stream_id': stream_id,
                            'message': _err_str or f'{_err_label}.',
                            'type': _err_type,
                            'hint': _err_hint,
                        })
                    except Exception:
                        pass
                    # Clear stream/pending state so the session does not appear
                    # "agent_running" on reload after a silent failure.
                    # Persist the error so it survives page reload.
                    # _error=True ensures _sanitize_messages_for_api excludes it from
                    # subsequent API calls so the LLM never sees its own error as prior context.
                    s.pending_user_message = None
                    s.pending_attachments = []
                    s.pending_started_at = None
                    return  # apperror already closes the stream on the client side

                # ── Handle context compression side effects ──
                # If compression fired inside run_conversation, the agent may have
                # rotated its session_id. Detect and fix the mismatch so the WebUI
                # continues writing to the correct session file.
                #
                # Lock migration: when session_id rotates, we alias the new ID to
                # the *same* Lock object under SESSION_AGENT_LOCKS so that
                # subsequent callers using _get_session_agent_lock(new_sid) get the
                # same Lock the streaming thread is already holding.  We then pop
                # the old-id entry to prevent a leak.  This is safe because we
                # already hold _agent_lock (the Lock object itself), so the
                # Note: session title generation is fully delegated to the SDK
                # via maybe_auto_title() in agent/turn_context.py — WebUI does
                # not write the title column directly (CLAUDE.md: webui only
                # writes __webui-suffixed columns). SDK emits a `title` SSE
                # event via the _on_session_title callback wired in
                # _on_session_title().
                # Read token/cost usage from the agent object (if available)
                input_tokens = getattr(agent, 'session_prompt_tokens', 0) or 0
                output_tokens = getattr(agent, 'session_completion_tokens', 0) or 0
                estimated_cost = getattr(agent, 'session_estimated_cost_usd', None)
                s.input_tokens = (s.input_tokens or 0) + input_tokens
                s.output_tokens = (s.output_tokens or 0) + output_tokens
                if estimated_cost:
                    s.estimated_cost = (s.estimated_cost or 0) + estimated_cost
                # Persist context-window data from the compressor so the
                # frontend ContextUsageIndicator can restore after page refresh.
                _cc = getattr(agent, 'context_compressor', None)
                if _cc:
                    s.context_length = getattr(_cc, 'context_length', 0) or 0
                    s.last_prompt_tokens = getattr(_cc, 'last_prompt_tokens', 0) or 0
                    s.threshold_tokens = getattr(_cc, 'threshold_tokens', 0) or 0
                # Persist tool-call summaries even when the final message history only
                # kept bare tool rows and omitted explicit assistant tool_call IDs.
                tool_calls = _extract_tool_calls_from_messages(
                    s.messages,
                    live_tool_calls=_live_tool_calls,
                )
                s.tool_calls = tool_calls
                s.pending_user_message = None
                s.pending_attachments = []
                s.pending_started_at = None

                # ── Step 2: sync __webui columns to DB ──────────────────
                s.sync_webui_metadata()

                # ── Step 3: reload from DB to guarantee cache == DB ─────
                # On cancel, cancel_stream handles this instead.
                if not cancel_event.is_set():
                    from app.api.models import Session as _SessionCls
                    _fresh = _SessionCls.load(session_id)
                    if _fresh and _fresh.messages:
                        s.messages = _fresh.messages

                # ── Step 4: re-apply post-processing on reloaded messages ──
                # DB stores raw SDK content; XML strip, reasoning dist,
                # and attachments must be re-applied.  Timestamp stamping
                # is skipped because __webui columns were backfilled in
                # step 2 and reloaded from DB.
                _postprocess_messages(
                    s.messages,
                    start_idx=0,
                    msg_text=msg_text,
                    attachments=attachments,
                    all_message_ts=None,       # DB already has timestamps
                    reasoning_text=_reasoning_text,
                )
            usage = {'input_tokens': input_tokens, 'output_tokens': output_tokens, 'estimated_cost': estimated_cost}
            # Include context window data from the agent's compressor for the UI indicator
            _cc = getattr(agent, 'context_compressor', None)
            if _cc:
                usage['context_length'] = getattr(_cc, 'context_length', 0) or 0
                usage['threshold_tokens'] = getattr(_cc, 'threshold_tokens', 0) or 0
                usage['last_prompt_tokens'] = getattr(_cc, 'last_prompt_tokens', 0) or 0
            # (reasoning trace already attached + saved above, before s.sync_webui_metadata())
            # Leftover-steer delivery: if a /steer was queued (via
            # api/chat/steer) but the agent finished its turn before
            # reaching a tool-result boundary that would consume it,
            # the text is still stashed in agent._pending_steer. Drain
            # it now and emit a pending_steer_leftover SSE event so the
            # frontend can queue it for the next turn — same fallback
            # path as the CLI in cli.py:8788-8794.
            try:
                _drain_pending_steer = getattr(agent, '_drain_pending_steer', None)
                _leftover = _drain_pending_steer() if _drain_pending_steer else None
                if _leftover:
                    put('pending_steer_leftover', {
                        'session_id': session_id,
                        'text': str(_leftover),
                    })
            except Exception:
                logger.debug("Failed to drain pending steer for session %s", session_id)
            raw_session = s.compact() | {'messages': s.messages, 'tool_calls': tool_calls}

            # Note: session title is generated by the SDK (maybe_auto_title in
            # agent/turn_context.py) and pushed to the frontend via the
            # _on_session_title callback registered on the agent — WebUI does
            # not write the title column itself. The done event below triggers
            # the frontend to reload sessions from the backend, which then
            # picks up whatever title the SDK has persisted.
            logger.info(
                "[done] session=%s stream=%s subscribers=%d",
                session_id[:12], stream_id[:8],
                len(q._subscribers) if hasattr(q, '_subscribers') else -1,
            )
            put('done', {
                'session': redact_session_data(raw_session),
                'usage': usage,
            })
            # Emit metering stats for the header TPS label
            meter_stats = meter().get_stats()
            meter_stats['session_id'] = session_id
            put('metering', meter_stats)
        finally:
            # Stop the live metering ticker
            _metering_stop.set()
            # Unregister the gateway approval callback and unblock any threads
            # still waiting on approval (e.g. stream cancelled mid-approval).
            # Use the SAME key that was registered (this turn's _sdk_key),
            # never a fresh derivation: if the recorded map ever moved, a
            # re-derived key would miss and the callback would stay in
            # _gateway_notify_cbs for the life of the process.  The
            # derivation stays only as a defensive fallback.
            if _approval_registered and _unreg_notify is not None:
                try:
                    _unreg_notify(_sdk_key or sdk_session_key(session_id))
                except Exception:
                    logger.debug("Failed to unregister approval callback")
            if _clarify_registered and _unreg_clarify_notify is not None:
                try:
                    _unreg_clarify_notify(session_id)
                except Exception:
                    logger.debug("Failed to unregister clarify callback")
            with _ENV_LOCK:
                if old_cwd is None: os.environ.pop('TERMINAL_CWD', None)
                else: os.environ['TERMINAL_CWD'] = old_cwd
                if old_exec_ask is None: os.environ.pop('HERMES_EXEC_ASK', None)
                else: os.environ['HERMES_EXEC_ASK'] = old_exec_ask
                if old_gateway_session is None: os.environ.pop('HERMES_GATEWAY_SESSION', None)
                else: os.environ['HERMES_GATEWAY_SESSION'] = old_gateway_session
                if old_hermes_home is None: os.environ.pop('HERMES_HOME', None)
                else: os.environ['HERMES_HOME'] = old_hermes_home
                # BROWSER_CDP_URL / proxies: never mutated globally anymore
                # (see the turn-start comment) — nothing to restore.
            # Clear per-thread session context (ContextVar)
            try:
                clear_session_vars(_session_ctx_tokens)
            except Exception:
                pass

        # Close any remaining xterm windows for this session
        try:
            from app.api.cli_viewer import cleanup_session_xterms
            cleanup_session_xterms(session_id)
        except Exception:
            pass

        # ── Chrome tab cleanup (receptionist) ──
        # Tabs die with their connection automatically; this sweeps
        # leaked sockets left behind by a crashed tool process when the
        # setting is enabled (default: session).
        try:
            from app.api.config import load_settings as _load_settings
            _s = _load_settings()
            if _s.get('observer_tab_cleanup', 'session') == 'session':
                from app.api.global_desktop import get_global_desktop
                _n = get_global_desktop().close_session_tabs(session_id)
                if _n:
                    logger.info(
                        "Closed %d orphaned browser connection(s) for session %s",
                        _n, session_id[:12],
                    )
        except Exception:
            pass

        # ── Goal continuation (post-turn) ──
        # If a standing goal is active, evaluate the last assistant response
        # and auto-continue if the goal is not yet achieved (CLI behaviour).
        try:
            from hermes_cli.goals import GoalManager
            mgr = GoalManager(session_id)
            if mgr.is_active():
                last_response = ""
                for m in reversed(s.messages or []):
                    if isinstance(m, dict) and m.get("role") == "assistant":
                        last_response = str(m.get("content", ""))
                        break
                if last_response:
                    decision = mgr.evaluate_after_turn(last_response, user_initiated=False)
                    # Merge any subgoals added by a concurrent /subgoal command.
                    # evaluate_after_turn calls save_goal() which can overwrite
                    # subgoals added mid-turn.  The handler tags s._pending_subgoals
                    # so we can merge them back and re-save.
                    _pending = getattr(s, '_pending_subgoals', None)
                    if _pending is not None and mgr._state:
                        if _pending != (mgr._state.subgoals or []):
                            mgr._state.subgoals = list(_pending)
                            from hermes_cli.goals import save_goal as _save_goal
                            _save_goal(session_id, mgr._state)
                    s._pending_subgoals = None
                    # Re-check against SessionDB: the goal may have been
                    # paused/cleared from another thread (e.g. /goal pause)
                    # while this turn was running.  Only enqueue if the goal
                    # is STILL active after reloading from disk.
                    if decision.get("should_continue"):
                        from hermes_cli.goals import load_goal as _reload_goal
                        fresh = _reload_goal(session_id)
                        if fresh is None or fresh.status != "active":
                            logger.debug(
                                "Goal continuation skipped for session %s: "
                                "goal no longer active (status=%s)",
                                session_id, fresh.status if fresh else None,
                            )
                        else:
                            prompt = decision.get("continuation_prompt")
                            if prompt:
                                from app.api.config import SESSION_MESSAGE_QUEUE, SESSION_MESSAGE_QUEUE_LOCK, _MAX_QUEUE_LENGTH
                                with SESSION_MESSAGE_QUEUE_LOCK:
                                    q = SESSION_MESSAGE_QUEUE.get(session_id)
                                    if q is None:
                                        q = []
                                        SESSION_MESSAGE_QUEUE[session_id] = q
                                    if len(q) < _MAX_QUEUE_LENGTH:
                                        # Preserve goal text as original_content so the
                                        # continuation prompt isn't exposed in chat history.
                                        _goal_text = (fresh.goal if fresh else None) or ""
                                        q.append({
                                            "message": prompt,
                                            "model": s.model,
                                            "workspace": s.workspace,
                                            "attachments": [],
                                            "original_content__webui": _goal_text,
                                        })
                                logger.debug("Goal continuation enqueued for session %s (verdict=%s)",
                                             session_id, decision.get("verdict"))
        except Exception as e:
            logger.debug("Goal continuation check failed for session %s: %s", session_id, e)

        # Dequeue any queued message for this session (success path)
        _dequeue_next(session_id)

    except Exception as e:
        _tb_str = traceback.format_exc()
        print(
            f'[webui] stream error for session {session_id}'
            f' | type={type(e).__name__!r} | msg={str(e)!r}\n'
            + _tb_str,
            flush=True,
        )
        err_str = str(e)
        # For exceptions with no message (e.g. bare AssertionError), fall back to
        # the last line of the traceback which usually contains the most useful info.
        if not err_str:
            _tb_lines = [l.strip() for l in _tb_str.splitlines() if l.strip()]
            # Use "ExceptionType (at file:line)" format so users see something actionable
            _loc = _tb_lines[-2] if len(_tb_lines) >= 2 else ''
            err_str = f'{type(e).__name__}: (no message){(" — " + _loc) if _loc else ""}'
        # Sanitize HTML from provider error responses — some providers return
        # full HTML pages (e.g. nginx "404 page not found") instead of JSON errors.
        # Strip HTML tags to avoid rendering raw markup in the chat message.
        _stripped = re.sub(r'<[^>]+>', ' ', err_str)
        _stripped = re.sub(r'\s+', ' ', _stripped).strip()
        if _stripped != err_str:
            err_str = _stripped
        _exc_lower = err_str.lower()
        _exc_is_missing_key = _is_missing_key_error(err_str)
        # Classify before saving so the error message can be persisted to the session.
        # Check quota exhaustion first — OpenAI billing 429s use insufficient_quota which
        # also matches rate-limit patterns, so order matters.
        _exc_is_quota = (not _exc_is_missing_key) and _is_quota_error(err_str)
        _exc_is_rate_limit = (not _exc_is_quota) and (
            'rate limit' in _exc_lower or '429' in err_str or 'RateLimitError' in type(e).__name__
        )
        _exc_is_auth = (
            '401' in err_str
            or 'AuthenticationError' in type(e).__name__
            or 'authentication' in _exc_lower
            or 'unauthorized' in _exc_lower
            or 'invalid api key' in _exc_lower
            or 'no cookie auth credentials' in _exc_lower
        )
        _exc_is_not_found = (
            '404' in err_str
            or 'not found' in _exc_lower
            or 'does not exist' in _exc_lower
            or 'model not found' in _exc_lower
            or 'model_not_found' in _exc_lower
            or 'invalid model' in _exc_lower
            or 'does not match any known model' in _exc_lower
            or 'unknown model' in _exc_lower
        )
        if _exc_is_missing_key:
            _exc_label, err_str, _exc_hint = _missing_key_wording(
                runs_configured_default
            )
            _exc_type = 'model_unavailable'
            # Keep the provider/env-var detail in the server log (printed
            # above) and show a short, Settings-oriented message to the user.
        elif _exc_is_quota:
            _exc_label, _exc_type, _exc_hint = (
                'Out of credits', 'quota_exhausted',
                'Your provider account is out of credits. Top up your balance or switch providers via `hermes model`.',
            )
        elif _exc_is_rate_limit:
            _exc_label, _exc_type, _exc_hint = (
                'Rate limit reached', 'rate_limit',
                'Rate limit reached. The fallback model (if configured) was also exhausted. Try again in a moment.',
            )
        elif _exc_is_auth:
            _exc_label, _exc_type, _exc_hint = (
                'Authentication error', 'auth_mismatch',
                'The selected model may not be supported by your configured provider. '
                'Run `hermes model` in your terminal to switch providers, then restart the WebUI.',
            )
        elif _exc_is_not_found:
            _exc_label, _exc_type, _exc_hint = (
                'Model not found', 'model_not_found',
                'The selected model was not found by the provider. '
                'Check the model ID in Settings or run `hermes model` to verify it exists for your provider.',
            )
        else:
            _exc_label, _exc_type, _exc_hint = 'Error', 'error', ''
        # Whether this thread still owns the session.  When cancel_stream() has
        # already released the stream (interrupt mode, eager release), the
        # session may be claimed by a new stream before this except block runs.
        # We must not mutate session state or dequeue in that case — the active
        # stream's own exit handler will handle cleanup and dequeue.
        _owned = True
        if s is not None:
            if _checkpoint_stop is not None:
                _checkpoint_stop.set()
            if _ckpt_thread is not None:
                _ckpt_thread.join(timeout=15)
            _lock_ctx = _agent_lock if _agent_lock is not None else contextlib.nullcontext()
            with _lock_ctx:
                # Guard: only mutate session if we are still the active stream.
                # After cancel_stream (interrupt mode), stream may have been
                # replaced by a new one.
                if stream_manager.get_stream_id(s.session_id) != stream_id:
                    _owned = False
                if _owned:
                    # Ephemeral (/btw) sessions skip all persistence — do not
                    # backfill their transcript either.
                    if not ephemeral:
                        # The thread died before the result was assigned to
                        # s.messages, so the in-memory transcript is stale.
                        # Reload what the SDK persisted (the inbound user turn
                        # is crash-persisted before the first LLM call) so the
                        # frontend completion reload does not drop it, then
                        # make sure this turn's user message survives (#38).
                        try:
                            from app.api.models import _get_session_db
                            _db = _get_session_db()
                            if _db is not None:
                                _db_messages = _db.get_messages(s.session_id)
                                if _db_messages:
                                    s.messages = _db_messages
                                    # DB content is raw — re-run the global
                                    # post-processing (XML strip / reasoning).
                                    _postprocess_messages(s.messages)
                        except Exception:
                            logger.debug(
                                "Failed to reload messages after stream error for %s",
                                s.session_id, exc_info=True,
                            )
                        _ensure_failed_user_message(s, msg_text)
                    s.pending_user_message = None
                    s.pending_attachments = []
                    s.pending_started_at = None
        _apperror_payload: dict = {'message': err_str, 'type': _exc_type}
        if _exc_hint:
            _apperror_payload['hint'] = _exc_hint
        put('apperror', _apperror_payload)
        # Also push via notify channel (same rationale as inner handler).
        try:
            from app.api.notify_stream import notify_stream as _ns
            _ns.put('apperror', {
                'session_id': s.session_id,
                'stream_id': stream_id,
                **_apperror_payload,
            })
        except Exception:
            pass
        # Check for queued messages before cleanup so the dequeued stream
        # can register itself in stream_manager before the current stream is popped.
        # Skip if we lost ownership — the active stream's exit handler will dequeue.
        if _owned:
            _dequeue_next(session_id)
    finally:
        # Stop periodic checkpoint thread if it was started (Issue #765)
        if _checkpoint_stop is not None:
            _checkpoint_stop.set()
        if _ckpt_thread is not None:
            _ckpt_thread.join(timeout=15)
        _clear_thread_env()  # TD1: always clear thread-local context
        # End the stream via StreamManager (handles ReplayableStream.close())
        _cleanup_stream_after_run(s, stream_id)
        with STREAMS_LOCK:
            CANCEL_FLAGS.pop(stream_id, None)
            AGENT_INSTANCES.pop(stream_id, None)  # Clean up agent instance reference
            STREAM_PARTIAL_TEXT.pop(stream_id, None)  # Clean up partial text buffer (#893)

# ============================================================
# SECTION: HTTP Request Handler
# do_GET: read-only API endpoints + SSE stream + static HTML
# do_POST: mutating endpoints (session CRUD, chat, upload, approval)
# Routing is a flat if/elif chain. See docs/architecture.md section 4.1.
# ============================================================


def _dequeue_next(session_id: str) -> None:
    """If the session has a queued message, dequeue and start a new agent thread.

    Called from the streaming thread's finally block (success/error exit) and
    from cancel_stream() (cancel exit).  The caller must NOT hold any lock that
    _run_agent_streaming needs to acquire internally.
    """
    from app.api.config import SESSION_MESSAGE_QUEUE, SESSION_MESSAGE_QUEUE_LOCK

    with SESSION_MESSAGE_QUEUE_LOCK:
        q = SESSION_MESSAGE_QUEUE.get(session_id)
        if not q:
            return
        payload = q.pop(0)
        if not q:
            del SESSION_MESSAGE_QUEUE[session_id]

    # Spawn new agent thread outside the lock
    stream_id = uuid.uuid4().hex
    try:
        s = get_session(session_id)
    except KeyError:
        return
    # Guard: if the session already has an active stream (e.g. interrupt mode
    # started a new stream before this dequeue fired), re-enqueue the message
    # so the active stream's own exit handler picks it up when it finishes.
    if stream_manager.get_stream_id(s.session_id):
        with SESSION_MESSAGE_QUEUE_LOCK:
            q = SESSION_MESSAGE_QUEUE.get(session_id)
            if q is None:
                q = []
                SESSION_MESSAGE_QUEUE[session_id] = q
            q.insert(0, payload)
        return
    stream_id = stream_manager.begin_stream(s)
    if not stream_id:
        return
    with _get_session_agent_lock(session_id):
        s.pending_user_message = payload.get("message", "")
        s.pending_attachments = payload.get("attachments", [])
        _oc = payload.get("original_content", "")
        if _oc:
            s._pending_original_message = _oc
        s.pending_started_at = time.time()
        s.sync_webui_metadata()
    thr = threading.Thread(
        target=_run_agent_streaming,
        args=(
            session_id,
            payload.get("message", ""),
            payload.get("model", s.model),
            payload.get("workspace", s.workspace),
            stream_id,
            payload.get("attachments", []),
        ),
        daemon=True,
    )
    thr.start()


def _try_steer(session_id: str, text: str) -> dict:
    """Attempt to inject steer text into the running agent for a session.

    Returns {"accepted": bool, "fallback": str|None, "stream_id": str|None}.
    Does NOT format an HTTP response — caller handles that.
    """
    from app.api import config as _cfg

    with _cfg.SESSION_AGENT_CACHE_LOCK:
        cached = _cfg.SESSION_AGENT_CACHE.get(session_id)
    if not cached:
        return {"accepted": False, "fallback": "no_cached_agent", "stream_id": None}
    agent = cached[0]
    if not hasattr(agent, "steer"):
        return {"accepted": False, "fallback": "agent_lacks_steer", "stream_id": None}

    try:
        s = get_session(session_id)
    except KeyError:
        return {"accepted": False, "fallback": "session_not_found", "stream_id": None}
    active_stream_id = stream_manager.get_stream_id(session_id)
    if not active_stream_id:
        return {"accepted": False, "fallback": "not_running", "stream_id": None}
    stream_alive = stream_manager.get_stream_by_id(active_stream_id) is not None
    if not stream_alive:
        return {"accepted": False, "fallback": "stream_dead", "stream_id": None}

    try:
        accepted = bool(agent.steer(text))
    except Exception:
        return {"accepted": False, "fallback": "steer_error", "stream_id": active_stream_id}

    return {"accepted": accepted, "fallback": None, "stream_id": active_stream_id}


def _handle_chat_steer(handler, body: dict) -> bool:
    """Inject a /steer payload into the active agent for a session.

    Delegates to _try_steer() for the core logic, then formats an HTTP response.
    """
    from app.api.helpers import j, bad

    sid = str((body or {}).get("session_id", "") or "").strip()
    text = str((body or {}).get("text", "") or "").strip()
    if not sid:
        return bad(handler, "session_id required")
    if not text:
        return bad(handler, "text required")

    result = _try_steer(sid, text)
    return j(handler, result)


def _interrupt_session_delegations(session_id: str) -> int:
    """Stop the session's in-flight delegations (best effort, issue #121).

    Returns how many children were interrupted; 0 when the SDK delegation
    API is unavailable or the interrupt fails.  Only the user-initiated
    stop paths call this: in busy_input_mode=interrupt the child must keep
    running and its result must still reach the session's next turn.
    """
    try:
        from tools.async_delegation import interrupt_for_session
    except ImportError:
        logger.debug("[cancel] SDK delegation API unavailable; children keep running")
        return 0
    try:
        return interrupt_for_session(
            origin_ui_session_id=session_id, reason="session cancelled",
        )
    except Exception:
        logger.debug(
            "[cancel] interrupt_for_session failed for session=%s", session_id,
            exc_info=True,
        )
        return 0


def cancel_stream(stream_id: str, *, discard_completions: bool = False) -> bool:
    """Signal an in-flight stream to cancel. Returns True if the stream existed.

    Waits for the agent thread to fully exit before performing session cleanup,
    so ``s.messages`` is guaranteed to be in its final state with no race
    between cancel_stream and the agent thread's _restore_reasoning_metadata.

    ``discard_completions`` marks the session as "stopped by the user" and
    interrupts its in-flight delegations: a child that finishes afterwards
    must not re-activate the cancelled session (issue #121).  It stays off
    by default because the busy_input_mode=interrupt path and the shutdown
    path cancel a turn too -- there the child has to keep running and its
    result still has to reach the session.

    Step order:
      1. Set cancel flag
      1b. User-initiated stop: mark the session + interrupt its children
      2. Wait for agent to appear in AGENT_INSTANCES (timeout 5 s)
      3. Call agent.interrupt()
      4. Wait for agent thread to exit (AGENT_INSTANCES removed by finally)
      5. Pop stream state + session cleanup + "Interrupted." separator
    """
    # ── Step 1: set cancel flag ──────────────────────────────────────────
    with STREAMS_LOCK:
        if stream_manager.get_stream_by_id(stream_id) is None:
            return False
        flag = CANCEL_FLAGS.get(stream_id)
        if flag:
            flag.set()
        agent = AGENT_INSTANCES.get(stream_id)
        # Capture partial text snapshot here so we don't lose it when the
        # agent thread's finally block pops STREAM_PARTIAL_TEXT (#893).
        # Setting cancel flag above causes on_token to accumulate a few
        # more in-flight tokens before the SDK sees interrupt — those
        # tokens are not visible to the user (put() drops them after
        # cancel), so missing them in the saved partial is consistent
        # with what the user saw streaming.
        _cancel_partial_text = STREAM_PARTIAL_TEXT.get(stream_id, '') or ''

    # ── Step 1b: user-initiated stop ─────────────────────────────────────
    # A completion that arrives from here on must not re-activate the
    # cancelled session (issue #121).  The marker is written BEFORE the
    # waits below (up to 15 s) so a child that finishes while the cancel
    # is still running cannot slip into the delivery path.
    if discard_completions:
        _stopped_session_id = stream_manager.get_session_id_by_stream_id(stream_id)
        if _stopped_session_id:
            mark_session_stopped(_stopped_session_id)
            _interrupt_session_delegations(_stopped_session_id)
        else:
            logger.warning(
                "[cancel] no session id for stopped stream %s — child "
                "completions may still re-activate the session", stream_id,
            )

    # ── Step 2: wait for agent to be initialised ─────────────────────────
    # The agent thread registers itself in AGENT_INSTANCES partway through
    # _run_agent_streaming.  If cancel arrives before that point the agent
    # object is None and we must poll until it appears.  Release the lock
    # during the wait so the agent thread can acquire it for registration.
    if agent is None:
        deadline = time.time() + 5.0
        while time.time() < deadline:
            time.sleep(0.05)
            with STREAMS_LOCK:
                agent = AGENT_INSTANCES.get(stream_id)
            if agent is not None:
                break

    # ── Step 3: interrupt ────────────────────────────────────────────────
    if agent:
        try:
            agent.interrupt("Cancelled by user")
        except Exception:
            logger.debug("Failed to interrupt agent for stream %s", stream_id)

        # Clear any pending clarify prompt so blocked tool calls can unwind.
        try:
            from app.api.clarify import clear_pending as _clear_clarify_pending
            if getattr(agent, "session_id", None):
                _clear_clarify_pending(agent.session_id)
        except Exception:
            pass

        _cancel_session_id = getattr(agent, 'session_id', None)
    else:
        _cancel_session_id = None

    # Signal that a cancel is in progress for this session.  New
    # /api/chat/start requests arriving mid-cancel will spin-wait on this
    # event instead of getting a 409.
    if _cancel_session_id:
        _cancel_done = threading.Event()
        _CANCEL_EVENTS[_cancel_session_id] = _cancel_done

    # ── Step 4: wait for agent thread to exit ────────────────────────────
    # The agent's finally block removes stream_id from AGENT_INSTANCES.
    # Once that happens s.messages is final (updated inside _agent_lock
    # before the finally runs) and it is safe to read / modify it.
    if agent:
        deadline = time.time() + 10.0
        while time.time() < deadline:
            with STREAMS_LOCK:
                if stream_id not in AGENT_INSTANCES:
                    break
            time.sleep(0.1)

    # ── Step 5: stream cleanup + session cleanup ─────────────────────────
    # Put a cancel event into the stream queue for the SSE client.
    q = stream_manager.get_stream_by_id(stream_id)
    if q:
        try:
            q.put('cancel', {'message': 'Cancelled by user'})
        except Exception:
            pass
    # Defensive: ensure stream_manager is fully cleaned regardless of
    # whether the agent thread's finally has run. In normal flow the
    # thread's finally already called end_stream() before popping
    # AGENT_INSTANCES, so this is idempotent. In edge cases (hung
    # thread, no thread at all) this is what cleans stream_manager.
    # Must run AFTER the sentinel put above so the cancel event
    # reaches the queue before the queue is closed.
    try:
        stream_manager.cleanup_by_stream_id(stream_id)
    except Exception:
        logger.debug("stream_manager cleanup failed for %s", stream_id)
    # Find session_id for this stream to end it properly
    with STREAMS_LOCK:
        CANCEL_FLAGS.pop(stream_id, None)
        AGENT_INSTANCES.pop(stream_id, None)

    if _cancel_session_id:
        try:
            with _get_session_agent_lock(_cancel_session_id):
                # Evict cached agent so the next stream creates a fresh instance.
                try:
                    from app.api.config import SESSION_AGENT_CACHE, SESSION_AGENT_CACHE_LOCK
                    with SESSION_AGENT_CACHE_LOCK:
                        SESSION_AGENT_CACHE.pop(_cancel_session_id, None)
                except Exception:
                    pass
                try:
                    _cs = get_session(_cancel_session_id)
                    _pre_roles = [m.get('role', '?') for m in (_cs.messages or [])]
                    _pre_user_texts = [
                        str(m.get('content', ''))[:60] for m in (_cs.messages or [])
                        if m.get('role') == 'user'
                    ]
                    logger.debug(
                        "[dedup-diagnostic] cancel_stream session cleanup | "
                        "session=%s | msgs=%d | roles=%s",
                        _cancel_session_id, len(_cs.messages or []), _pre_roles,
                    )
                    print(
                        f'[dedup] CANCEL_CLEANUP session={_cancel_session_id} '
                        f'msgs={len(_cs.messages or [])} roles={_pre_roles} '
                        f'user_texts={_pre_user_texts}',
                        flush=True,
                    )

                    _prev_count = len(_cs.messages or [])

                    # ── Reload messages from state.db ──────────────────
                    # The SDK has already flushed the partial turn to DB.
                    # Reload to get the complete picture (old messages +
                    # partial user/assistant/tool messages) instead of
                    # appending [User interrupted] which loses the partial
                    # result and violates the "webui never writes message
                    # rows" principle.
                    try:
                        from app.api.models import _get_session_db
                        _db = _get_session_db()
                        if _db is not None:
                            _db_messages = _db.get_messages(_cs.session_id)
                            # Only overwrite in-memory messages if state.db
                            # actually has a record for this session. An empty
                            # result means the SDK hasn't flushed any turns yet
                            # (or this session was never persisted — e.g. cancel
                            # arrived before the first message) and overwriting
                            # would silently drop user / partial content.
                            if _db_messages:
                                _cs.messages = _db_messages
                    except Exception:
                        pass

                    # ── Persist partial streamed text as a _partial message ──
                    # cancel_stream captured the in-memory STREAM_PARTIAL_TEXT
                    # buffer (accumulated by on_token during streaming) at Step 1
                    # so we can persist it as an assistant message tagged
                    # _partial=True.  The model sees this content as prior context
                    # on the next user turn, letting it continue from where the
                    # user cut it off.  _partial=True (NOT _error=True) is
                    # deliberate — _sanitize_messages_for_api() keeps partial
                    # messages in the conversation history sent to the LLM (#893).
                    _now = time.time()
                    _stripped_partial = _strip_partial_for_cancel(_cancel_partial_text)
                    if _stripped_partial:
                        _cs.messages.append({
                            'role': 'assistant',
                            'content': _stripped_partial,
                            '_partial': True,
                            'timestamp': int(_now),
                            'timestamp__webui': _now,
                        })

                    # ── Insert cancel marker unconditionally ────────────────
                    # Always append *Task cancelled.* on cancel so the DB
                    # carries a durable record that a turn was interrupted.
                    # This also ensures role alternation — without it a
                    # dangling user message would produce consecutive users
                    # on the next turn, causing the SDK to merge them and
                    # break _persist_user_message_idx tracking.
                    # _error=True keeps _sanitize_messages_for_api() from
                    # forwarding this to the model as a prior assistant turn.
                    _sep = {
                        'role': 'assistant',
                        'content': '*Task cancelled.*',
                        '_error': True,
                        'timestamp': int(_now),
                        'timestamp__webui': _now,
                    }
                    _cs.messages.append(_sep)
                    # NOTE: sole (extended) exception to the webui-no-message-writes rule.
                    # We may write up to two messages: the _partial text above
                    # (only when STREAM_PARTIAL_TEXT had visible content), and
                    # always this marker.  Both are needed for role alternation
                    # on the next turn — see the comment block above.
                    if _stripped_partial:
                        _db.append_message(
                            session_id=_cs.session_id,
                            role='assistant',
                            content=_stripped_partial,
                        )
                    _db.append_message(
                        session_id=_cs.session_id,
                        role='assistant',
                        content='*Task cancelled.*',
                    )

                    # ── Restore original_content__webui ─────────────────
                    # The streaming thread attached this to _agent_msgs but
                    # the cancel guard skipped s.messages = _agent_msgs.
                    # Apply it to the reloaded user message here so
                    # sync_webui_metadata backfills it to state.db.
                    _pending_original = getattr(_cs, '_pending_original_message', None)
                    if _pending_original:
                        for _m in reversed(_cs.messages):
                            if isinstance(_m, dict) and _m.get('role') == 'user':
                                _m['original_content__webui'] = _pending_original
                                _cs._pending_original_message = None
                                break

                    # ── Post-process reloaded messages ─────────────────
                    # XML strip and reasoning distribution run globally
                    # (DB stores raw content).  Timestamp stamping uses
                    # the real-time timestamps collected during streaming
                    # (saved to s._all_message_ts above).
                    _postprocess_messages(
                        _cs.messages,
                        start_idx=_prev_count,
                        all_message_ts=getattr(_cs, '_all_message_ts', None),
                    )

                    _cs.pending_user_message = None
                    _cs.pending_attachments = []
                    _cs.pending_started_at = None

                    _cs.sync_webui_metadata()

                    _post_roles = [m.get('role', '?') for m in _cs.messages]
                    _post_user_texts = [
                        str(m.get('content', ''))[:60] for m in _cs.messages
                        if m.get('role') == 'user'
                    ]
                    logger.debug(
                        "[dedup-diagnostic] cancel_stream AFTER | session=%s | "
                        "msgs=%d | roles=%s | user_texts=%s",
                        _cancel_session_id, len(_cs.messages),
                        _post_roles, _post_user_texts,
                    )
                    print(
                        f'[dedup] CANCEL_AFTER session={_cancel_session_id} '
                        f'msgs={len(_cs.messages)} roles={_post_roles} '
                        f'user_texts={_post_user_texts}',
                        flush=True,
                    )
                except Exception:
                    logger.debug(
                        "Failed to clear session state on cancel for %s",
                        _cancel_session_id,
                    )
        finally:
            if _cancel_session_id:
                _done = _CANCEL_EVENTS.pop(_cancel_session_id, None)
                if _done:
                    _done.set()

    _dequeue_next(_cancel_session_id)
    return True


def stop_session_everything(session_id: str) -> dict:
    """Stop everything the user can see: main turn and every child (#121).

    Entry point is the SESSION, not a stream: ``cancel_stream`` returns
    immediately when main has no live stream (Step 1), which is exactly the
    state this operation exists for — main already ended, children still
    running.

    Order matters. The stop marker is written first, before any lookup or
    wait, so a child completing during teardown cannot slip into the
    delivery path. Children are interrupted next (best-effort), and main is
    torn down last through the normal ``cancel_stream`` path.

    ``discard_completions=False`` is deliberate: the marker and the child
    interrupts have already been handled here, and passing ``True`` would
    only repeat them. The default path then performs main's full teardown
    (wait for the agent thread, pop stream state, write the separator).

    Returns ``{"main": bool, "children": int}``.
    """
    if not session_id:
        return {"main": False, "children": 0}

    mark_session_stopped(session_id)
    children = _interrupt_session_delegations(session_id)

    stream_id = stream_manager.get_stream_id(session_id)
    main_stopped = bool(stream_id) and cancel_stream(stream_id)
    return {"main": main_stopped, "children": children}
