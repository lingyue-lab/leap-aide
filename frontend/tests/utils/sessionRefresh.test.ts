import { describe, it, expect } from 'vitest';
import { shouldApplyBackendSnapshot } from '@/utils/sessionRefresh';

/**
 * Regression tests for the session-switch refresh guard.
 *
 * refreshFromBackend() used to replace the on-screen messages with the backend
 * snapshot unconditionally. For a delegated subagent session the snapshot can
 * lag the live replay buffer (the child process writes state.db; the session
 * read may be an older copy, or omit events not yet persisted), which made the
 * newest tool card disappear from the session view.
 */
describe('shouldApplyBackendSnapshot', () => {
  it('rejects a snapshot shorter than the live buffer', () => {
    // 59 persisted messages must not erase a 110-message live transcript.
    expect(shouldApplyBackendSnapshot(110, 59)).toBe(false);
  });

  it('applies a snapshot that is at least as complete as the live buffer', () => {
    expect(shouldApplyBackendSnapshot(59, 110)).toBe(true);
    expect(shouldApplyBackendSnapshot(110, 110)).toBe(true);
  });

  it('applies the snapshot when there is no live buffer', () => {
    expect(shouldApplyBackendSnapshot(0, 1)).toBe(true);
    expect(shouldApplyBackendSnapshot(0, 110)).toBe(true);
  });

  it('never applies an empty snapshot', () => {
    expect(shouldApplyBackendSnapshot(0, 0)).toBe(false);
    expect(shouldApplyBackendSnapshot(10, 0)).toBe(false);
  });
});
