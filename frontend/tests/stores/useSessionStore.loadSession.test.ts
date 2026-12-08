import { describe, it, expect, beforeEach, vi } from 'vitest';
import { useSessionStore } from '@/stores/useSessionStore';
import type { Session } from '@/types';

const SID = 'abcdef123456';

function okResponse(session: unknown) {
  return { ok: true, json: async () => ({ session }) };
}

function stub(): Session {
  return { session_id: SID, title: 'stub', messages: [] } as Session;
}

describe('useSessionStore.loadSession — failure reporting', () => {
  beforeEach(() => {
    useSessionStore.setState({
      sessions: [],
      currentSessionId: SID,
      currentSession: stub(),
      loading: false,
      error: null,
    });
    (globalThis as unknown as { fetch: ReturnType<typeof vi.fn> }).fetch = vi.fn();
  });

  it('retries once and returns true when the retry succeeds', async () => {
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
    fetchMock.mockRejectedValueOnce(new Error('network down'));
    fetchMock.mockResolvedValueOnce(
      okResponse({
        session_id: SID,
        title: 'Loaded',
        message_count: 1,
        messages: [{ role: 'user', content: 'hi' }],
      }),
    );

    const ok = await useSessionStore.getState().loadSession(SID);

    expect(ok).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(useSessionStore.getState().currentSession?.title).toBe('Loaded');
    expect(useSessionStore.getState().currentSession?.messages).toHaveLength(1);
  });

  it('returns false after both attempts fail and keeps the current session', async () => {
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
    fetchMock.mockRejectedValue(new Error('network down'));

    const ok = await useSessionStore.getState().loadSession(SID);

    expect(ok).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(useSessionStore.getState().currentSession?.title).toBe('stub');
    expect(useSessionStore.getState().loading).toBe(false);
    expect(useSessionStore.getState().error).toContain('network down');
  });

  it('rejects a payload that declares history but carries none', async () => {
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
    fetchMock.mockResolvedValue(
      okResponse({ session_id: SID, title: 'Loaded', message_count: 4, messages: [] }),
    );

    const ok = await useSessionStore.getState().loadSession(SID);

    expect(ok).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    // The empty payload must not replace the current session (or it would
    // present as a legitimately loaded, empty conversation).
    expect(useSessionStore.getState().currentSession?.title).toBe('stub');
  });
});
