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


def revoke_pattern(session_id: str, pattern_key: str) -> bool:
    """Drop *pattern_key* from the session allowlist.

    Returns True only when the pattern was actually present, matching the
    "revoked" answer the frontend shows.
    """
    if not session_id or not pattern_key:
        return False
    key = sdk_session_key(session_id)
    with _sdk_lock:
        patterns = _sdk_session_approved.get(key)
        if not patterns or pattern_key not in patterns:
            return False
        patterns.discard(pattern_key)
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
