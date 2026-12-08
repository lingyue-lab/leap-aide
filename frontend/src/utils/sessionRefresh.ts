/**
 * Decide whether a backend session snapshot may replace the message list that
 * is currently on screen for the same session.
 *
 * A snapshot can lag the live stream buffer: delegated subagent sessions are
 * written to state.db by the child agent process, and a session read can
 * return an older copy than the replay buffer already on screen (or omit
 * events the buffer has but the DB has not persisted yet). Replacing a longer
 * live buffer with such a snapshot makes the newest tool card vanish from the
 * subagent session view.
 *
 * Keep the live buffer unless the snapshot is at least as complete. An empty
 * snapshot never replaces anything — callers already show persisted messages
 * in that case.
 */
export function shouldApplyBackendSnapshot(
  liveMessageCount: number,
  snapshotMessageCount: number,
): boolean {
  if (snapshotMessageCount <= 0) return false;
  return liveMessageCount <= snapshotMessageCount;
}
