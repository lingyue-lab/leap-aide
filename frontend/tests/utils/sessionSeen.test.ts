import { describe, it, expect, beforeEach, vi } from 'vitest';
import type { MockInstance } from 'vitest';
import type { SessionListItem } from '@/types';

// `sessionSeen.ts` keeps its dedup cache in a module-level Map, so every test
// needs a FRESH module instance — otherwise the cache leaks from one `it()`
// block into the next and the network assertions become order-dependent.
// `vi.resetModules()` + dynamic imports give each test a clean module graph
// (fresh dedup cache, fresh store, fresh api service).
let useSessionStore: typeof import('@/stores/useSessionStore').useSessionStore;
let sessionService: typeof import('@/services/api').sessionService;
let markSessionSeen: typeof import('@/utils/sessionSeen').markSessionSeen;

type MarkSeen = (sessionId: string, msgCount: number) => Promise<{ ok: boolean }>;

let mockedMark: MockInstance<MarkSeen>;

const lastSeenOf = (sid: string) =>
  useSessionStore.getState().sessions.find((s) => s.session_id === sid)?.last_seen_msg_count;

const sessionFixture: SessionListItem = {
  session_id: 's1',
  title: 's1',
  created_at: 0,
  message_count: 14,
  last_seen_msg_count: 10,
};

beforeEach(async () => {
  vi.restoreAllMocks();
  vi.resetModules();
  ({ useSessionStore } = await import('@/stores/useSessionStore'));
  ({ sessionService } = await import('@/services/api'));
  ({ markSessionSeen } = await import('@/utils/sessionSeen'));
  mockedMark = vi
    .spyOn(sessionService, 'markSessionSeen')
    .mockResolvedValue({ ok: true });
  useSessionStore.setState({
    sessions: [sessionFixture],
    currentSessionId: null,
    currentSession: null,
  });
});

describe('markSessionSeen — local update always runs, dedup only guards the network', () => {
  it('advances the store read position to the message count', () => {
    markSessionSeen('s1');
    expect(lastSeenOf('s1')).toBe(14);
    expect(mockedMark).toHaveBeenCalledWith('s1', 14);
  });

  it('clears the badge even when the store read position was rolled back externally', () => {
    // The stale-push rollback scenario: the store's read position was moved
    // back to 10 by a stale upsert_session push, while the dedup map still
    // remembers that 14 was already sent. The badge must be cleared again
    // and NO second network request may be issued.
    markSessionSeen('s1');                       // first call: sends 14
    expect(mockedMark).toHaveBeenCalledTimes(1);

    useSessionStore.getState().updateSessionLastSeen('s1', 10); // stale rollback
    expect(lastSeenOf('s1')).toBe(10);

    markSessionSeen('s1');                       // second call: local update only
    expect(lastSeenOf('s1')).toBe(14);
    expect(mockedMark).toHaveBeenCalledTimes(1);
  });

  it('does nothing when there is no unread message', () => {
    // The read position is set to 20, i.e. strictly ABOVE the session's
    // `message_count` (14), so the "no unread" branch (14 <= 20) is taken
    // while a stray store write would be observable: `updateSessionLastSeen`
    // writes `message_count` unconditionally, so it would DOWNGRADE the read
    // position from 20 to 14. Using 14 here would make that write
    // indistinguishable from the no-op we are asserting.
    useSessionStore.getState().updateSessionLastSeen('s1', 20);
    markSessionSeen('s1');
    expect(mockedMark).not.toHaveBeenCalled();
    expect(lastSeenOf('s1')).toBe(20);
  });

  it('clears the dedup entry when the network request fails so the next call retries', async () => {
    mockedMark.mockRejectedValueOnce(new Error('boom'));
    markSessionSeen('s1');
    expect(lastSeenOf('s1')).toBe(14);          // optimistic value is kept
    await new Promise((r) => setTimeout(r, 0));  // let the .catch handler run

    // The failed request never reached the server, so the server's read
    // position is still the old one — the local read position is rolled back
    // to 10 (a stale push, or the optimistic value being discarded) so that
    // the retry below actually has unread messages to act on.
    useSessionStore.getState().updateSessionLastSeen('s1', 10);

    markSessionSeen('s1');                       // retry: the count is sent again
    expect(mockedMark).toHaveBeenCalledTimes(2);
    expect(mockedMark).toHaveBeenLastCalledWith('s1', 14);
  });

  it('ignores an unknown session id', () => {
    markSessionSeen('does-not-exist');
    expect(mockedMark).not.toHaveBeenCalled();
  });

  it('touches neither the store nor the network at the equality boundary', () => {
    // Equality boundary: msgCount === lastSeen.  The guard must be `<=`,
    // not `<`:  a `<` guard would write the same value back to the store AND
    // issue one redundant POST per equality (write amplification).
    // The read position is set to 14 — equal to the session's message_count —
    // so a value-based assertion cannot distinguish "no write" from "a write
    // of the same value"; the store action is spied for that.
    useSessionStore.getState().updateSessionLastSeen('s1', 14);
    const updateSpy = vi.spyOn(useSessionStore.getState(), 'updateSessionLastSeen');

    markSessionSeen('s1');

    expect(updateSpy).not.toHaveBeenCalled();
    expect(mockedMark).not.toHaveBeenCalled();
    expect(lastSeenOf('s1')).toBe(14);
  });
});
