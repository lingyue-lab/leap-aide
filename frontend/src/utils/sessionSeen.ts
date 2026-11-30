/**
 * sessionSeen — Unified "mark session as seen" with msg_count dedup.
 *
 * All trigger points (click, scroll, focus, auto-read) call `markSessionSeen()`.
 * The local store update ALWAYS runs — it is the action that clears the unread
 * badge. The per-session `lastSentMsgCount` map only guards the NETWORK
 * request: it skips the API call when the count has not changed, but it never
 * prevents the local update. Otherwise a stale push that rolled the read
 * position back would leave the badge permanently stuck.
 */
import { useSessionStore } from '@/stores/useSessionStore';
import { sessionService } from '@/services/api';
import { ts } from '@/utils/logTs';

/** Per-session msg_count already persisted to the backend. */
const lastSentMsgCount = new Map<string, number>();

/**
 * Mark a session as seen (clear unread badge).
 *
 * Optimistic: the local store read position is always advanced to
 * `message_count` before the network round-trip.
 * Dedup: guards the network request only — the API call is skipped when
 * `msg_count` equals the last value already sent to the backend.
 */
export function markSessionSeen(sessionId: string): void {
  const sessions = useSessionStore.getState().sessions;
  const session = sessions.find((s) => s.session_id === sessionId);
  if (!session) return;

  const msgCount = session.message_count ?? 0;
  const lastSeen = session.last_seen_msg_count ?? 0;

  // No unread messages — nothing to do
  if (msgCount <= lastSeen) return;

  console.debug(`[${ts()}] [SessionSeen] marking seen`, {
    sessionId: sessionId.slice(0, 12),
    msgCount,
    lastSeen,
    unread: msgCount - lastSeen,
  });

  // Optimistic update — ALWAYS runs. The local update is what clears the
  // badge; "this count was already sent" must never skip it, otherwise a
  // stale push that rolled the read position back becomes permanent.
  useSessionStore.getState().updateSessionLastSeen(sessionId, msgCount);

  // Dedup guards the NETWORK request only.
  if (lastSentMsgCount.get(sessionId) === msgCount) {
    console.debug(`[${ts()}] [SessionSeen] skipped network (dedup)`, { sessionId: sessionId.slice(0, 12), msgCount });
    return;
  }
  lastSentMsgCount.set(sessionId, msgCount);

  // Persist to backend (fire-and-forget)
  sessionService.markSessionSeen(sessionId, msgCount).catch(() => {
    // On failure, clear the cache so the next call retries
    lastSentMsgCount.delete(sessionId);
  });
}
