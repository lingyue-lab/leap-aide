import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render } from '@testing-library/react';
import { useSessionStore } from '@/stores/useSessionStore';
import { setChatPanelActive } from '@/utils/panelTabs';

vi.mock('@/utils/providersGate', () => ({ gateProviders: vi.fn().mockResolvedValue('passed') }));
vi.mock('@/utils/sessionSeen', () => ({ markSessionSeen: vi.fn() }));
vi.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ logout: vi.fn(), authEnabled: false }),
}));

// eslint-disable-next-line @typescript-eslint/no-require-imports
const { default: NavTabs } = await import('@/components/sidebar/NavTabs');

const dotCount = () => document.querySelectorAll('.nav-tab-dot').length;

const seed = (sessions: Array<Record<string, unknown>>, currentSessionId: string | null = null) => {
  useSessionStore.setState({
    sessions: sessions as never,
    currentSessionId,
    currentSession: null,
  });
};

beforeEach(() => {
  setChatPanelActive(true);
  useSessionStore.setState({ sessions: [], currentSessionId: null, currentSession: null });
});

describe('NavTabs — chat panel unread dot', () => {
  it('shows the dot when a session has unread messages', () => {
    seed([{ session_id: 's1', title: 's1', created_at: 0, message_count: 14, last_seen_msg_count: 10 }]);
    render(<NavTabs activePanel="chat" onPanelChange={() => {}} />);
    expect(dotCount()).toBe(1);
  });

  it('hides the dot when every session is read', () => {
    seed([{ session_id: 's1', title: 's1', created_at: 0, message_count: 14, last_seen_msg_count: 14 }]);
    render(<NavTabs activePanel="chat" onPanelChange={() => {}} />);
    expect(dotCount()).toBe(0);
  });

  it('does not count the session the user is currently reading', () => {
    seed(
      [{ session_id: 's1', title: 's1', created_at: 0, message_count: 14, last_seen_msg_count: 10 }],
      's1'
    );
    render(<NavTabs activePanel="chat" onPanelChange={() => {}} />);
    expect(dotCount()).toBe(0);
  });

  it('counts the current session when the chat panel is not active', () => {
    setChatPanelActive(false);
    seed(
      [{ session_id: 's1', title: 's1', created_at: 0, message_count: 14, last_seen_msg_count: 10 }],
      's1'
    );
    render(<NavTabs activePanel="chat" onPanelChange={() => {}} />);
    expect(dotCount()).toBe(1);
  });

  it('does not count a streaming session', () => {
    seed([
      { session_id: 's1', title: 's1', created_at: 0, message_count: 14, last_seen_msg_count: 10, active_stream_id: 'st-1' },
    ]);
    render(<NavTabs activePanel="chat" onPanelChange={() => {}} />);
    expect(dotCount()).toBe(0);
  });
});
