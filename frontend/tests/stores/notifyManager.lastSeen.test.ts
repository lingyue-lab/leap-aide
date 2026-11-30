import { describe, it, expect, beforeEach, vi } from 'vitest';
import type { MockInstance } from 'vitest';
import { handleNotifyEvent } from '@/stores/notifyManager';
import { useSessionStore } from '@/stores/useSessionStore';
import { useSidebarPanelStore } from '@/stores/useSidebarPanelStore';
import { setChatPanelActive, isChatPanelActive } from '@/utils/panelTabs';
import { sessionService } from '@/services/api';

vi.mock('@/stores/streamManager', () => ({
  startSessionStream: vi.fn().mockResolvedValue(undefined),
  getActiveSessionIds: vi.fn().mockReturnValue([]),
  getSessionStreamState: vi.fn().mockReturnValue(null),
  clearSessionStream: vi.fn(),
  handleReplayEvent: vi.fn(),
}));

// `vi.spyOn` on the real service keeps the rest of the module graph intact
// (a `vi.mock('@/services/api')` would break the other services that
// `stores/useWorkspaceStore` etc. import from the same module).
// The annotation is explicit because `ReturnType<typeof vi.spyOn>` widens the
// signature to `(this: unknown, ...args: unknown[]) => unknown`, which does
// not accept the spy's real type under strict mode.
type MarkSeen = (sessionId: string, msgCount: number) => Promise<{ ok: boolean }>;

let mockedMark: MockInstance<MarkSeen>;

const seed = (session: Record<string, unknown>) => {
  useSessionStore.setState({
    sessions: [session as never],
    currentSessionId: null,
    currentSession: null,
  });
};

const lastSeenOf = (sid: string) =>
  useSessionStore.getState().sessions.find((s) => s.session_id === sid)?.last_seen_msg_count;

beforeEach(() => {
  vi.restoreAllMocks();
  mockedMark = vi
    .spyOn(sessionService, 'markSessionSeen')
    .mockResolvedValue({ ok: true });
  // Order matters: `useSidebarPanelStore.setState` fires the store subscriber
  // in utils/panelTabs.ts, which re-derives the chat-panel flag from
  // `activePanel`.  The store reset must therefore come FIRST and the
  // explicit `setChatPanelActive(false)` LAST — otherwise the subscriber
  // would flip the flag back to TRUE and the baseline would be a no-op.
  useSidebarPanelStore.setState({ activePanel: 'chat' });
  setChatPanelActive(false);
  useSessionStore.setState({
    sessions: [],
    currentSessionId: null,
    currentSession: null,
    loading: false,
    error: null,
  });
});

describe('notifyManager — last_seen merge is monotonic', () => {
  it('does NOT lower the local read position when a stale push arrives', () => {
    seed({ session_id: 's1', title: 's1', created_at: 0, message_count: 14, last_seen_msg_count: 14 });

    handleNotifyEvent('upsert_session', {
      session_id: 's1',
      message_count: 14,
      last_seen_msg_count: 10,
    });

    expect(lastSeenOf('s1')).toBe(14);
  });

  it('follows a HIGHER read position pushed by another client', () => {
    seed({ session_id: 's1', title: 's1', created_at: 0, message_count: 14, last_seen_msg_count: 4 });

    handleNotifyEvent('upsert_session', {
      session_id: 's1',
      message_count: 14,
      last_seen_msg_count: 14,
    });

    expect(lastSeenOf('s1')).toBe(14);
  });

  it('accepts the pushed read position when the message count shrank (history truncated)', () => {
    seed({ session_id: 's1', title: 's1', created_at: 0, message_count: 14, last_seen_msg_count: 14 });

    handleNotifyEvent('upsert_session', {
      session_id: 's1',
      message_count: 3,
      last_seen_msg_count: 1,
    });

    expect(lastSeenOf('s1')).toBe(1);
    expect(useSessionStore.getState().sessions[0]?.message_count).toBe(3);
  });

  it('advances the read position of the session the user is currently reading', () => {
    seed({ session_id: 's1', title: 's1', created_at: 0, message_count: 10, last_seen_msg_count: 10 });
    useSessionStore.setState({ currentSessionId: 's1' });
    setChatPanelActive(true);

    handleNotifyEvent('upsert_session', {
      session_id: 's1',
      message_count: 14,
      last_seen_msg_count: 10,
    });

    expect(lastSeenOf('s1')).toBe(14);
    expect(mockedMark).toHaveBeenCalledWith('s1', 14);
  });

  it('does NOT advance the read position of a background session', () => {
    seed({ session_id: 's1', title: 's1', created_at: 0, message_count: 10, last_seen_msg_count: 10 });
    useSessionStore.setState({ currentSessionId: 'other' });
    setChatPanelActive(true);

    handleNotifyEvent('upsert_session', {
      session_id: 's1',
      message_count: 14,
      last_seen_msg_count: 10,
    });

    expect(lastSeenOf('s1')).toBe(10);
    expect(mockedMark).not.toHaveBeenCalled();
  });

  it('does NOT advance the read position when the chat panel is not active', () => {
    seed({ session_id: 's1', title: 's1', created_at: 0, message_count: 10, last_seen_msg_count: 10 });
    useSessionStore.setState({ currentSessionId: 's1' });
    setChatPanelActive(false);

    handleNotifyEvent('upsert_session', {
      session_id: 's1',
      message_count: 14,
      last_seen_msg_count: 10,
    });

    expect(lastSeenOf('s1')).toBe(10);
    expect(mockedMark).not.toHaveBeenCalled();
  });

  it('follows the sidebar panel when it is switched away from chat programmatically', () => {
    // utils/providersGate.ts → openProvidersSettings() jumps to the Settings
    // panel without going through NavTabs.switchPanel(). The chat panel flag
    // must still report "not chat", otherwise the session the user stopped
    // reading would keep hiding its unread badge.
    useSidebarPanelStore.getState().setActivePanel('settings');
    expect(isChatPanelActive()).toBe(false);

    useSidebarPanelStore.getState().setActivePanel('chat');
    expect(isChatPanelActive()).toBe(true);
  });
});
