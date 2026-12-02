"""Canonical SDK session keys shared by every approval call site.

The agent SDK (``tools.approval``) keys all of its per-session approval
state -- ``_gateway_queues``, ``_gateway_notify_cbs``, ``_pending``,
``_session_approved`` and ``_session_yolo`` -- by the value that
``get_current_session_key()`` returns.  For the WebUI that value is the
PREFIXED ``agent:main:webui:dm:<session_id>``, never the bare WebUI
session id.

LeapAide both registers the approval notify callback (agent thread) and
later resolves, lists and revokes approvals (HTTP handlers), so both
sides must use ONE key.  ``note_session_key`` records the key an agent
thread actually used at the registration site; ``sdk_session_key``
returns that recorded key and falls back to the canonical prefix when
nothing was recorded (a session that is not currently streaming).
"""

import threading

# The canonical WebUI session key prefix.  Single definition: streaming.py
# and routes.py import this instead of re-typing the literal.
PREFIX = "agent:main:webui:dm:"

# Lock ordering: this is a LEAF lock.  ``sdk_session_key`` and
# ``note_session_key`` are called from inside ``tools.approval._lock``
# regions (streaming.py, routes.py), and that lock is a plain non-reentrant
# ``threading.Lock``.  These functions must therefore never acquire another
# project lock while ``_lock`` is held: a future call made from inside an
# approval-lock region would invert the order and deadlock.
_lock = threading.Lock()
_recorded: dict[str, str] = {}


def note_session_key(session_id: str, sdk_key: str) -> None:
    """Record the SDK session key an agent thread used for *session_id*.

    Called once per turn at the notify-registration site, where the real
    key is known.  Blank values are ignored so an empty id or key can
    never shadow the prefix fallback.  Thread-safe: concurrent agent
    threads for different sessions never see each other's key.
    """
    if not session_id or not str(session_id).strip():
        return
    if not sdk_key or not str(sdk_key).strip():
        return
    with _lock:
        _recorded[session_id] = sdk_key


def sdk_session_key(session_id: str) -> str:
    """Return the SDK session key for a WebUI *session_id*.

    The key recorded by ``note_session_key`` wins; otherwise the
    canonical prefixed form is derived.  A blank/absent session id is
    returned unchanged (there is no session to key on).

    Idempotent: an id that already carries ``PREFIX`` is returned
    unchanged.  Callers normalise defensively (``routes.submit_pending``
    is handed whatever the caller has), and a second prefix would file
    the entry under a key no reader ever looks at.
    """
    if not session_id or not str(session_id).strip():
        return session_id
    with _lock:
        recorded = _recorded.get(session_id)
    if recorded:
        return recorded
    if str(session_id).startswith(PREFIX):
        return session_id
    return f"{PREFIX}{session_id}"
