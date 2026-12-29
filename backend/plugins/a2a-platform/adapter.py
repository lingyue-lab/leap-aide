"""Thin override of the bundled Hermes A2A inbound platform adapter."""

from __future__ import annotations

import logging
import os
from typing import Any, Optional

from plugins.platforms.a2a import adapter as _upstream_adapter
from plugins.platforms.a2a import protocol as _upstream_protocol

logger = logging.getLogger(__name__)

__all__ = ["A2AAdapter", "resolve_max_pingpong_turns"]

_DEFAULT_MAX_PINGPONG_TURNS = 5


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
    """A2A inbound adapter enforcing sync subagent delivery and turn limits.

    A2A callers wait on a single HTTP JSON-RPC response or SSE stream, so
    async fire-and-forget subagent delivery would strand child results outside
    the caller's turn. Setting ``supports_async_delivery = False`` makes
    ``delegate_task`` execute parallel fan-out batches and return results
    within the active A2A turn while preserving upstream 5s SSE keepalives and
    the default 300s ``A2A_REPLY_TIMEOUT``.

    Anti-loop turn limiting is evaluated in ``_prepare_task`` using
    ``resolve_max_pingpong_turns()`` so ``A2A_MAX_PINGPONG_TURNS=0`` truly
    disables the cap and values above 20 are respected without mutating the
    global ``protocol.max_pingpong_turns`` function.
    """

    supports_async_delivery: bool = False

    def __init__(self, config: Any, **kwargs: Any) -> None:
        super().__init__(config, **kwargs)
        self._pingpong_turns = self._turns
        self._turns = _PassThroughTurnTracker(self._pingpong_turns)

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
        scope = self._scope_for_agent(agent) if hasattr(self, "_scope_for_agent") else ()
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
            turn = self._pingpong_turns.track(context_id)
            if turn > max_turns:
                return self._reject_for_turn_limit(context_id, peer, turn, max_turns, agent), None

        return super()._prepare_task(params, peer, agent=agent)
