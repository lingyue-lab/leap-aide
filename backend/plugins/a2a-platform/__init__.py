"""LeapAide thin override plugin for the bundled Hermes A2A platform.

Re-registers the bundled outbound client tools and replaces the deferred
``a2a`` platform entry with our subclassed ``A2AAdapter``, reusing the bundled
helper functions and ``platform_hint`` without modifying the Hermes SDK.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

__all__ = ["register"]


def _capture_upstream_platform_kwargs(upstream_a2a) -> dict[str, Any]:
    """Read platform registration metadata (including platform_hint) from upstream."""
    captured: dict[str, Any] = {}

    class _CaptureContext:
        def register_tool(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def register_platform(self, *_args: Any, **kwargs: Any) -> None:
            captured.update(kwargs)

    upstream_a2a.register(_CaptureContext())
    return captured


def register(ctx) -> None:
    """Plugin entry point called by the Hermes plugin loader."""
    from plugins.platforms import a2a as upstream_a2a

    # 1) Re-register bundled outbound client tools.
    try:
        from plugins.platforms.a2a.tools import register_tools

        register_tools(ctx)
    except Exception:
        logger.warning("A2A override: failed to register bundled client tools", exc_info=True)

    # 2) Register the subclassed inbound platform adapter, reusing bundled
    #    lifecycle helpers and platform_hint.
    from .adapter import A2AAdapter

    upstream_kwargs = _capture_upstream_platform_kwargs(upstream_a2a)
    platform_hint = upstream_kwargs.get("platform_hint") or getattr(upstream_a2a, "platform_hint", "")
    if not platform_hint:
        raise RuntimeError("Bundled plugins.platforms.a2a.register did not supply platform_hint")

    platform_kwargs: dict[str, Any] = {
        **upstream_kwargs,
        "name": "a2a",
        "label": upstream_kwargs.get("label", "A2A"),
        "adapter_factory": lambda cfg: A2AAdapter(cfg),
        "check_fn": upstream_a2a.check_requirements,
        "validate_config": upstream_a2a.validate_config,
        "is_connected": upstream_a2a.is_connected,
        "required_env": upstream_kwargs.get("required_env", []),
        "install_hint": upstream_kwargs.get("install_hint", "No extra packages needed (stdlib only)"),
        "setup_fn": upstream_a2a.interactive_setup,
        "platform_hint": platform_hint,
    }
    ctx.register_platform(**platform_kwargs)
