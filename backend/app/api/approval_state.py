"""Read and write the agent SDK's real per-session approval state.

The SDK owns the approval structures: ``approve_session()`` adds to
``_session_approved`` (a dict of sets keyed by the SDK session key),
``approve_permanent()`` adds to ``_permanent_approved`` (a set), and
``is_approved()`` reads both -- always under ``tools.approval._lock``.

The installed SDK build exports no list/revoke/restore helpers, so the
WebUI used to substitute no-op lambdas: the footer's approval list stayed
empty and revoke always failed.  This module bridges that gap by touching
the SDK's own structures under the SDK's own lock, which keeps it
consistent with every writer and with ``is_approved()``.  Using a local
lock here (or in the callers) would guard those structures with the wrong
mutex and race against the SDK.

All functions accept either the bare WebUI session id or the already
prefixed SDK key: ``sdk_session_key`` is idempotent.
"""

import threading

from app.api.session_keys import sdk_session_key

try:
    from tools.approval import _lock as _sdk_lock
    from tools.approval import _permanent_approved as _sdk_permanent_approved
    from tools.approval import _session_approved as _sdk_session_approved
except ImportError:  # SDK absent: degrade to empty, never fail at import.
    _sdk_lock = threading.Lock()
    _permanent_approved: set = set()
    _sdk_permanent_approved = _permanent_approved
    _sdk_session_approved: dict = {}


def session_patterns(session_id: str) -> set:
    """Return a copy of the patterns approved for *session_id* this session.

    The live set is never returned: callers serialise it to JSON and
    persist it, and a leaked reference would let them mutate SDK state
    without the lock.
    """
    if not session_id:
        return set()
    key = sdk_session_key(session_id)
    with _sdk_lock:
        return set(_sdk_session_approved.get(key, ()))


def permanent_patterns() -> set:
    """Return a copy of the permanent allowlist patterns."""
    with _sdk_lock:
        return set(_sdk_permanent_approved)


def _alias_group(pattern_key: str) -> set:
    """Return every spelling that counts as the same approval as *pattern_key*.

    The SDK's ``is_approved`` matches by alias group: a canonical
    description and the historical regex-derived key are the same approval,
    so approving one approves both.  A revoke that removed only the key it
    was handed would therefore leave the approval in place.

    The SDK exposes the table through a private helper; use it when it is
    available and fall back to the key itself otherwise (a lone key still
    revokes cleanly, it just cannot reach a sibling spelling).
    """
    try:
        from tools.approval import _approval_key_aliases
    except ImportError:
        return {pattern_key}
    try:
        aliases = _approval_key_aliases(pattern_key)
    except Exception:
        return {pattern_key}
    return set(aliases) if aliases else {pattern_key}


def approve_keys(session_id: str, patterns) -> None:
    """Approve every key in *patterns* for *session_id* (idempotent).

    One approval persists a single key -- the SDK's ``detect_dangerous_command``
    returns on the first matching pattern, so ``pattern_key`` is one
    description.  A gateway prompt can additionally carry a ``tirith:<rule>``
    key, which is a separate approval family.  Approving them together
    mirrors what the gateway thread does, so the WebUI and the SDK agree on
    what was approved.
    """
    if not session_id or not patterns:
        return
    key = sdk_session_key(session_id)
    with _sdk_lock:
        target = _sdk_session_approved.setdefault(key, set())
        for pattern in patterns:
            if pattern:
                target.add(pattern)


def revoke_pattern(session_id: str, pattern_key: str) -> bool:
    """Revoke the approval *pattern_key* belongs to.

    The SDK treats a canonical description and its historical regex key as
    ONE approval: ``is_approved`` matches any alias of the key.  Revoking
    therefore clears the requested key together with every alias spelling
    of it, so the approval it stood for is gone.  Other approvals (other
    keys, including a tirith rule) are untouched -- each footer entry is
    its own approval.

    Returns True only when the pattern was actually present, matching the
    "revoked" answer the frontend shows.
    """
    if not session_id or not pattern_key:
        return False
    key = sdk_session_key(session_id)
    group = _alias_group(pattern_key)
    with _sdk_lock:
        patterns = _sdk_session_approved.get(key)
        if not patterns or pattern_key not in patterns:
            return False
        # Every spelling of this one approval goes with it.
        to_remove = {p for p in patterns if p == pattern_key
                     or (p in group) or (group & _alias_group(p))}
        for stale in to_remove:
            patterns.discard(stale)
        return True


def restore_patterns(session_id: str, patterns) -> None:
    """Re-add persisted *patterns* for *session_id* (idempotent).

    Used after a server restart, when the SDK's in-memory state is empty
    but the session JSON still carries ``session_approved``.
    """
    if not session_id or not patterns:
        return
    key = sdk_session_key(session_id)
    with _sdk_lock:
        target = _sdk_session_approved.setdefault(key, set())
        for pattern in patterns:
            if pattern:
                target.add(pattern)


def apply_session_mode(session_id: str, mode: str) -> None:
    """Align the SDK's per-session YOLO bypass with the persisted *mode*.

    YOLO lives only in the SDK process's ``_session_yolo`` set, while the
    WebUI persists ``mode`` in state.db.  A server restart empties the
    set, so a session whose UI still says ``yolo`` would otherwise fall
    back to the configured approval mode (``approvals.mode``, smart by
    default) and raise approval cards.  Loading a session re-applies the
    persisted mode here, mirroring ``restore_patterns`` for the
    allowlist.

    Non-YOLO modes only clear a flag that is actually set: loading an
    ordinary session must not trigger the SDK's permission-mode release
    path (it revokes YOLO-derived computer-use resources) for a session
    that never had the bypass.
    """
    if not session_id:
        return
    try:
        from tools.approval import (
            disable_session_yolo,
            enable_session_yolo,
            is_session_yolo_enabled,
        )
    except ImportError:  # SDK absent: nothing to align.
        return
    key = sdk_session_key(session_id)
    if str(mode or "").strip().lower() == "yolo":
        enable_session_yolo(key)
    elif is_session_yolo_enabled(key):
        disable_session_yolo(key)
