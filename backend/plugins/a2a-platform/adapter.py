"""Thin override of the bundled Hermes A2A inbound platform adapter."""

from __future__ import annotations

import logging
import os
import sqlite3
from typing import Any, Optional
import urllib.parse

from plugins.platforms.a2a import adapter as _upstream_adapter
from plugins.platforms.a2a import protocol as _upstream_protocol

logger = logging.getLogger(__name__)

# Custom JSON-RPC error code within the -32050..-32059 space used by upstream.
ERR_CONTEXT_NOT_FOUND = -32053

_DEFAULT_MAX_PINGPONG_TURNS = 5

_LOCAL_SESSION_QUERY = (
    "SELECT ended_at FROM sessions "
    "WHERE session_key = ? AND LOWER(source) = 'a2a' "
    "ORDER BY started_at DESC LIMIT 1"
)
_FORWARDED_SESSION_QUERY = (
    "SELECT ended_at FROM sessions "
    "WHERE title = ? AND LOWER(source) = 'a2a' "
    "ORDER BY started_at DESC LIMIT 1"
)

__all__ = ["A2AAdapter", "ERR_CONTEXT_NOT_FOUND", "resolve_max_pingpong_turns"]


def _session_key_namespace(profile: str) -> str:
    """Mirror gateway/session.py namespace rules for A2A DM session keys."""
    if not profile or profile == "default":
        return "agent:main"
    return f"agent:{profile}"


def _context_not_found_error(req_id: Any, context_id: str) -> dict[str, Any]:
    """Build the JSON-RPC 2.0 error envelope for an invalid A2A Context.

    Bundled ``protocol.jsonrpc_error`` does not accept a ``data`` field, so we
    construct the error dict directly to match the contract.
    """
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {
            "code": ERR_CONTEXT_NOT_FOUND,
            "message": "CONTEXT_NOT_FOUND",
            "data": {
                "reason": "CONTEXT_NOT_FOUND",
                "contextId": context_id,
            },
        },
    }


def _query_session_active(db_path: Optional[str], query: str, param: str) -> bool:
    """Return True iff the newest matching A2A session row exists and is active."""
    if not db_path or not os.path.isfile(db_path):
        return False
    con = None
    try:
        uri = f"file:{urllib.parse.quote(db_path)}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=5)
        row = con.execute(query, (param,)).fetchone()
        return row is not None and row[0] is None
    except Exception:
        logger.warning("A2A override: failed to validate context in %s", db_path, exc_info=True)
        return False
    finally:
        if con is not None:
            con.close()


def resolve_max_pingpong_turns() -> int:
    """Return the configured A2A turn limit, or ``0`` for unlimited turns.

    - ``"0"`` disables anti-loop rejection (unlimited turns).
    - Any positive integer ``N`` enforces a cap of ``N`` without the legacy
      hardcoded 20-turn ceiling.
    - Unset, empty, non-integer, or negative values fall back to ``5``.
    """
    raw = os.getenv("A2A_MAX_PINGPONG_TURNS")
    if raw is None:
        return _DEFAULT_MAX_PINGPONG_TURNS
    try:
        value = int(raw.strip())
    except (ValueError, TypeError):
        return _DEFAULT_MAX_PINGPONG_TURNS
    if value < 0:
        return _DEFAULT_MAX_PINGPONG_TURNS
    return value


class _PassThroughTurnTracker:
    """Shim that suppresses upstream's clamped anti-loop rejection.

    ``track()`` always returns ``0``, which stays strictly below upstream's
    clamped ``max_pingpong_turns()`` lower bound of ``1``. ``reset()`` and all
    other attribute accesses delegate to the real ``TurnTracker`` so task
    cancellation still resets turn counts.
    """

    def __init__(self, real_tracker: Any) -> None:
        self._real = real_tracker

    def track(self, _context_id: str) -> int:
        return 0

    def reset(self, context_id: str) -> None:
        self._real.reset(context_id)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


class A2AAdapter(_upstream_adapter.A2AAdapter):
    """A2A inbound adapter enforcing sync delivery, context validation, and turn limits.

    A2A callers wait on a single HTTP JSON-RPC response or SSE stream, so
    async fire-and-forget subagent delivery would strand child results outside
    the caller's turn. Setting ``supports_async_delivery = False`` makes
    ``delegate_task`` execute parallel fan-out batches and return results
    within the active A2A turn while preserving upstream 5s SSE keepalives and
    the default 300s ``A2A_REPLY_TIMEOUT``.

    Explicit non-empty ``contextId`` values are validated against ``state.db``
    before task creation on ``SendMessage`` and before SSE headers are written
    on ``SendStreamingMessage``, so rejected contexts never consume a turn.

    Anti-loop turn limiting is evaluated in ``_prepare_task`` using
    ``resolve_max_pingpong_turns()`` so ``A2A_MAX_PINGPONG_TURNS=0`` truly
    disables the cap and values above 20 are respected without mutating the
    global ``protocol.max_pingpong_turns`` function.
    """

    supports_async_delivery: bool = False

    def __init__(self, config: Any, **kwargs: Any) -> None:
        super().__init__(config, **kwargs)
        self._real_turns = self._turns
        self._turns = _PassThroughTurnTracker(self._real_turns)

    def _is_valid_context(self, context_id: str, agent: Optional[dict] = None) -> bool:
        """Validate an explicit non-empty A2A contextId against state.db."""
        if not context_id.strip():
            return False

        resolved_agent = agent or self._agents[""]
        if not resolved_agent.get("local", True):
            profile = str(resolved_agent.get("profile") or resolved_agent.get("slug") or "").strip()
            slug = str(resolved_agent.get("slug") or profile or "agent")
            safe_ctx = _upstream_adapter._safe_context_slug(context_id)
            title = f"a2a-{slug}-{safe_ctx}"
            return _query_session_active(
                self._profile_state_db(profile),
                _FORWARDED_SESSION_QUERY,
                title,
            )

        profile = str(
            resolved_agent.get("profile") or getattr(self, "_active_profile", "default") or "default"
        ).strip()
        ns = _session_key_namespace(profile)
        session_key = f"{ns}:a2a:dm:{context_id}"
        return _query_session_active(
            self._profile_state_db(profile),
            _LOCAL_SESSION_QUERY,
            session_key,
        )

    def _validate_context_error(
        self,
        req_id: Any,
        params: dict,
        agent: Optional[dict] = None,
    ) -> Optional[dict[str, Any]]:
        """Return a -32053 error dict when params specifies an invalid contextId."""
        context_id = _upstream_protocol.extract_context_id(params)
        if not context_id:
            return None
        if self._is_valid_context(context_id, agent=agent):
            return None
        return _context_not_found_error(req_id, context_id)

    def _rpc_message_send(
        self,
        req_id: Any,
        params: dict,
        peer: str,
        agent: Optional[dict] = None,
        v1_response: bool = False,
    ) -> dict:
        err = self._validate_context_error(req_id, params, agent=agent)
        if err is not None:
            return err
        return super()._rpc_message_send(req_id, params, peer, agent=agent, v1_response=v1_response)

    def _rpc_message_stream(
        self,
        handler,
        req_id: Any,
        params: dict,
        peer: str,
        agent: Optional[dict] = None,
    ) -> None:
        # Reject before super() emits HTTP 200 text/event-stream headers.
        err = self._validate_context_error(req_id, params, agent=agent)
        if err is not None:
            handler._json(200, err)
            return
        super()._rpc_message_stream(handler, req_id, params, peer, agent=agent)

    def _reject_for_turn_limit(
        self,
        context_id: str,
        peer: str,
        turn: int,
        max_turns: int,
        agent: Optional[dict],
    ) -> dict:
        metrics = getattr(_upstream_protocol, "metrics", None)
        if metrics is not None:
            metrics.anti_loop_triggers += 1
        logger.warning(
            "A2A: anti-loop triggered for context %s (turn %d > %d)",
            context_id,
            turn,
            max_turns,
        )
        task_id = _upstream_protocol.new_task_id()
        scope = self._scope_for_agent(agent)
        rec = self.tasks.create(task_id, context_id, peer, *scope)
        self.tasks.complete(task_id, _upstream_protocol.STATE_REJECTED, "")
        return _upstream_protocol.build_task(
            task_id,
            context_id,
            _upstream_protocol.STATE_REJECTED,
            (
                f"Anti-loop protection: context {context_id} exceeded "
                f"{max_turns} turns. Start a new context or "
                f"increase A2A_MAX_PINGPONG_TURNS."
            ),
            created_at=rec["created_iso"],
        )

    def _prepare_task(
        self,
        params: dict,
        peer: str,
        agent: Optional[dict] = None,
    ) -> tuple[Optional[dict], Optional[dict]]:
        max_turns = resolve_max_pingpong_turns()
        raw_context_id = _upstream_protocol.extract_context_id(params)
        if raw_context_id:
            context_id = raw_context_id
        else:
            context_id = _upstream_protocol.new_context_id()
            params = dict(params)
            params["contextId"] = context_id

        if max_turns > 0:
            turn = self._real_turns.track(context_id)
            if turn > max_turns:
                return self._reject_for_turn_limit(context_id, peer, turn, max_turns, agent), None

        return super()._prepare_task(params, peer, agent=agent)
