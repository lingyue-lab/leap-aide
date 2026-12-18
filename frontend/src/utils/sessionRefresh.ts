/**
 * Decide whether a backend session snapshot may replace the message list
 * that is currently on screen for the same session.
 *
 * - An empty snapshot (count <= 0) never replaces anything: callers
 *   already show persisted messages, and an empty payload must not blank
 *   or backfill the view.
 * - A live stream owns the screen: while the session is streaming, its
 *   replay buffer is the newest content (this keeps the #130 protection
 *   and covers a reload that is in flight when a new stream starts).
 * - Otherwise the snapshot is authoritative: once the stream has ended
 *   the persisted transcript is the source of record (issue #166),
 *   including as a fallback when a live buffer was not cleared.
 *
 * The previous message-count comparison is gone: the replay buffer and
 * the persisted transcript are structurally different row sets for the
 * same conversation (one assistant row per streamed tool event vs the
 * store's merged rows), so "more messages wins" always misjudges which
 * side is newer.
 */
export function shouldApplyBackendSnapshot(
  streamIsLive: boolean,
  snapshotMessageCount: number,
): boolean {
  if (snapshotMessageCount <= 0) return false;
  if (streamIsLive) return false;
  return true;
}
