/**
 * unread — the single source of truth for "is this session unread?".
 *
 * Every unread indicator (Session Item badge, Workspace group dot, Chat
 * Panel dot) derives from these three functions, so they can never
 * disagree with each other.
 *
 * A null / missing last_seen_msg_count means "never marked as read" and
 * is treated as 0 — the conservative direction (show the unread state
 * rather than silently dropping it). The backend normalizes the values it
 * emits to non-negative integers, so this fallback only applies to
 * malformed payloads.
 */
import type { SessionListItem } from '@/types';

/** Read watermark for a session; null / missing means "never seen". */
export function effectiveLastSeen(
  session: Pick<SessionListItem, 'last_seen_msg_count'>
): number {
  return session.last_seen_msg_count ?? 0;
}

/** Number of messages the user has not read yet; never negative. */
export function unreadCount(
  session: Pick<SessionListItem, 'message_count' | 'last_seen_msg_count'>
): number {
  return Math.max(0, (session.message_count ?? 0) - effectiveLastSeen(session));
}

/**
 * Whether a session contributes to the unread indicators.
 *
 * Excluded:
 *   - the session the user is currently reading (currentSessionId AND the
 *     chat panel is active) — the user is looking at it right now;
 *   - a session that is currently streaming — the turn has not finished,
 *     so its unread state is not meaningful yet.
 */
export function isSessionUnread(
  session: SessionListItem,
  opts: { currentSessionId: string | null; chatPanelActive: boolean }
): boolean {
  if (unreadCount(session) <= 0) return false;
  if (opts.chatPanelActive && opts.currentSessionId === session.session_id) return false;
  if (session.active_stream_id) return false;
  return true;
}
