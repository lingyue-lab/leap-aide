import { describe, it, expect } from 'vitest';
import { shouldApplyBackendSnapshot } from '@/utils/sessionRefresh';

/**
 * Regression tests for the snapshot-vs-screen decision (issue #166).
 *
 * Once a stream has ended, the persisted transcript is the source of
 * record: the retired live buffer is gone and the snapshot must be
 * applied. While a stream is live it owns the screen — replacing its
 * messages with a racing snapshot would make the newest tool card
 * vanish (the #130 regression). An empty snapshot never replaces
 * anything, so an empty session renders empty instead of being
 * backfilled with another session's leftovers.
 */
describe('shouldApplyBackendSnapshot', () => {
  it('never applies an empty snapshot (count <= 0)', () => {
    expect(shouldApplyBackendSnapshot(false, 0)).toBe(false);
    expect(shouldApplyBackendSnapshot(true, 0)).toBe(false);
    expect(shouldApplyBackendSnapshot(false, -1)).toBe(false);
  });

  it('yields the screen to a live stream', () => {
    expect(shouldApplyBackendSnapshot(true, 116)).toBe(false);
    expect(shouldApplyBackendSnapshot(true, 1)).toBe(false);
  });

  it('applies the snapshot when no live stream owns the screen', () => {
    // No stream state at all, or a stream that already ended: the
    // snapshot is authoritative (including as a fallback when a live
    // buffer was not cleared).
    expect(shouldApplyBackendSnapshot(false, 116)).toBe(true);
    expect(shouldApplyBackendSnapshot(false, 1)).toBe(true);
  });
});
