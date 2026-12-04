"""StreamManager: global singleton managing all ReplayableStreams.

Provides session-keyed stream lifecycle (start/end) and lookup,
replacing the raw STREAMS/STREAMS_LOCK globals.
"""
import logging
import threading
import uuid

from app.api.config import ReplayableStream

logger = logging.getLogger(__name__)


class StreamManager:
    """Global singleton managing all ReplayableStreams."""

    def __init__(self):
        self._lock = threading.Lock()
        self._streams: dict[str, ReplayableStream] = {}      # stream_id -> stream
        self._session_streams: dict[str, str] = {}            # session_id -> stream_id
        self._on_end_callbacks: list = []                     # end_stream callbacks

    def register_on_end(self, callback):
        """Register an end_stream callback, triggered when a stream closes (used for cache eviction, etc.)."""
        self._on_end_callbacks.append(callback)

    def begin_stream(self, session) -> str | None:
        """Create a stream for *session*.  Returns stream_id or None if one already exists.

        Only updates ``_session_streams`` — session objects never hold
        ``active_stream_id``.  Pushes a begin_stream notification to the
        global notify stream so all connected frontends are informed.
        """
        session_id = session.session_id
        with self._lock:
            if session_id in self._session_streams:
                return None
            stream_id = uuid.uuid4().hex
            stream = ReplayableStream()
            self._streams[stream_id] = stream
            self._session_streams[session_id] = stream_id
        logger.debug("[begin_stream] session=%s stream=%s",
                     session_id[:12], stream_id[:8])
        # Push notify outside lock to avoid deadlocks
        try:
            from app.api.models import _notify_session_event
            _notify_session_event('begin_stream', session, stream_id)
        except Exception:
            # The session is already registered as busy; raising here would hand
            # the caller no stream_id and no way to roll back, wedging the
            # session for every later turn and completion (issue #75).
            logger.warning(
                "[begin_stream] notify failed for session=%s stream=%s",
                session_id[:12], stream_id[:8], exc_info=True,
            )
        return stream_id

    def end_stream(self, session, stream_id: str = None) -> str | None:
        """Close and remove stream for *session*.  Returns removed stream_id or None.

        Only updates ``_session_streams`` — session objects never hold
        ``active_stream_id``.  The 'end_stream' notify event has been removed;
        sidebar updates are handled by 'upsert_session' (via save_session) with
        the ``active_stream_id`` field.
        """
        session_id = session.session_id
        with self._lock:
            removed_id = self._session_streams.pop(session_id, None)
            if removed_id:
                stream = self._streams.pop(removed_id, None)
                if stream:
                    stream.close()
        # Fire callbacks outside the lock to avoid deadlocks (callbacks may acquire models.LOCK)
        if removed_id:
            logger.debug("[end_stream] session=%s removed=%s",
                         session_id[:12], removed_id[:8] if removed_id else None)
            # Update parent delegate children count (previously triggered by
            # _notify_session_event('end_stream') in models.py)
            parent_sid = getattr(session, 'parent_session_id', None)
            if parent_sid:
                from app.api.models import _update_parent_delegate_count
                _update_parent_delegate_count(parent_sid)
            for cb in self._on_end_callbacks:
                try:
                    cb(session_id)
                except Exception:
                    pass
        return removed_id

    def get_stream(self, session_id: str) -> ReplayableStream | None:
        """Get the ReplayableStream for a session_id."""
        with self._lock:
            stream_id = self._session_streams.get(session_id)
            return self._streams.get(stream_id) if stream_id else None

    def get_stream_id(self, session_id: str) -> str | None:
        """Get the stream_id for a session_id."""
        with self._lock:
            return self._session_streams.get(session_id)

    def get_active_session_ids(self) -> list[str]:
        """Return session IDs that currently have an active stream."""
        with self._lock:
            return list(self._session_streams.keys())

    def get_stream_by_id(self, stream_id: str) -> ReplayableStream | None:
        """Get the ReplayableStream by stream_id."""
        with self._lock:
            return self._streams.get(stream_id)

    def get_session_id_by_stream_id(self, stream_id: str) -> str | None:
        """Reverse lookup: the session id that owns *stream_id*.

        begin_stream() writes both maps and end_stream() /
        cleanup_by_stream_id() remove both, so a stream that
        get_stream_by_id() still knows about always has an owner.
        """
        with self._lock:
            for sid, mapped in self._session_streams.items():
                if mapped == stream_id:
                    return sid
            return None

    def subscribe(self, session_id: str):
        """Subscribe to a session's stream. Returns queue or None."""
        stream = self.get_stream(session_id)
        return stream.subscribe() if stream else None

    def active_count(self) -> int:
        """Return number of active streams."""
        with self._lock:
            return len(self._streams)

    def broadcast(self, event: str, data):
        """Broadcast an event to all active streams."""
        with self._lock:
            for stream in list(self._streams.values()):
                try:
                    stream.put(event, data)
                except Exception:
                    pass

    def cleanup_by_stream_id(self, stream_id: str) -> None:
        """Idempotent cleanup of all internal state for *stream_id*.

        Used by cancel_stream() as a defensive measure to ensure
        stream_manager is fully cleaned even when the agent thread's
        finally block never ran (thread hung, missing agent, test
        setup without a thread). Safe to call multiple times —
        already-removed entries are no-ops.

        Deliberately does NOT fire _on_end_callbacks: those are tied
        to end_stream() which has the session context. Defensive
        cleanup from cancel_stream shouldn't trigger downstream
        notification cascades.
        """
        with self._lock:
            stream = self._streams.pop(stream_id, None)
            # Reverse lookup: find any session_id whose stream_id
            # matches. Normal flow has at most one; the loop handles
            # any edge cases.
            for sid, mapped in list(self._session_streams.items()):
                if mapped == stream_id:
                    del self._session_streams[sid]
                    break
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass


stream_manager = StreamManager()


def filter_replay_history(history: list[tuple[str, dict | None]]) -> list[tuple[str, dict | None]]:
    """Filter a replay snapshot before sending it to a reconnecting client.

    Drops historical ``title`` events (the client re-fetches the
    authoritative title over HTTP on refresh, so a replayed title is always
    stale), ``clarify``/``approval`` events the user already answered or
    decided, and their internal ``*_resolved`` markers.
    Only replay snapshots pass through here; live events are never filtered.
    """
    resolved_clarify_ids: set = set()
    resolved_approval_ids: set = set()
    for event, data in history:
        if event == "clarify_resolved":
            cid = (data or {}).get("clarify_id")
            if cid:
                resolved_clarify_ids.add(cid)
        elif event == "approval_resolved":
            aid = (data or {}).get("approval_id")
            if aid:
                resolved_approval_ids.add(aid)

    filtered: list[tuple[str, dict | None]] = []
    for event, data in history:
        if event == "title":
            continue  # stale; the authoritative title comes from HTTP
        if event in ("clarify_resolved", "approval_resolved"):
            continue  # internal marker, not for the client
        if event == "clarify" and (data or {}).get("clarify_id") in resolved_clarify_ids:
            continue  # user already answered; don't re-prompt
        if event == "approval" and (data or {}).get("approval_id") in resolved_approval_ids:
            continue  # user already decided; don't re-prompt
        filtered.append((event, data))
    return filtered
