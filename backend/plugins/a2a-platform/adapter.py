"""Thin override of the bundled Hermes A2A inbound platform adapter."""

from __future__ import annotations

from plugins.platforms.a2a import adapter as _upstream_adapter

__all__ = ["A2AAdapter"]


class A2AAdapter(_upstream_adapter.A2AAdapter):
    """A2A inbound adapter enforcing synchronous subagent delivery.

    A2A callers wait on a single HTTP JSON-RPC response or SSE stream, so
    async fire-and-forget subagent delivery would strand child results outside
    the caller's turn. Setting ``supports_async_delivery = False`` makes
    ``delegate_task`` execute parallel fan-out batches and return results
    within the active A2A turn while preserving upstream 5s SSE keepalives and
    the default 300s ``A2A_REPLY_TIMEOUT``.
    """

    supports_async_delivery: bool = False
