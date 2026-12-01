import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render } from '@testing-library/react';
import SessionItem from '@/components/sidebar/SessionItem';
import { useSessionStore } from '@/stores/useSessionStore';
import { setChatPanelActive } from '@/utils/panelTabs';
import type { SessionListItem } from '@/types';

vi.mock('@/hooks/useSessionStreaming', () => ({
  useSessionStreaming: () => false,
}));

const session = (overrides: Partial<SessionListItem> = {}): SessionListItem =>
  ({
    session_id: 's1',
    title: 's1',
    created_at: 0,
    message_count: 0,
    ...overrides,
  }) as SessionListItem;

const badgeText = () => document.querySelector('.sidebar-item-unread')?.textContent ?? null;

beforeEach(() => {
  setChatPanelActive(true);
  useSessionStore.setState({
    sessions: [],
    currentSessionId: null,
    currentSession: null,
  });
});

describe('SessionItem — unread badge', () => {
  it('renders +N for an unread background session', () => {
    render(<SessionItem session={session({ message_count: 4, last_seen_msg_count: 0 })} isActive={false} onClick={() => {}} />);
    expect(badgeText()).toBe('+4');
  });

  it('renders 99+ when the unread count exceeds 99', () => {
    render(<SessionItem session={session({ message_count: 150, last_seen_msg_count: 0 })} isActive={false} onClick={() => {}} />);
    expect(badgeText()).toBe('99+');
  });

  it('renders +99 (not 99+) when the unread count is exactly 99', () => {
    render(<SessionItem session={session({ message_count: 99, last_seen_msg_count: 0 })} isActive={false} onClick={() => {}} />);
    expect(badgeText()).toBe('+99');
  });

  it('renders no badge when the session has no unread message', () => {
    render(<SessionItem session={session({ message_count: 10, last_seen_msg_count: 10 })} isActive={false} onClick={() => {}} />);
    expect(badgeText()).toBeNull();
  });

  it('hides the badge for the session the user is currently reading', () => {
    useSessionStore.setState({ currentSessionId: 's1' });
    render(<SessionItem session={session({ message_count: 14, last_seen_msg_count: 10 })} isActive={true} onClick={() => {}} />);
    expect(badgeText()).toBeNull();
  });

  it('shows the badge for the selected session when the chat panel is NOT active', () => {
    setChatPanelActive(false);
    useSessionStore.setState({ currentSessionId: 's1' });
    render(<SessionItem session={session({ message_count: 14, last_seen_msg_count: 10 })} isActive={true} onClick={() => {}} />);
    expect(badgeText()).toBe('+4');
  });

  it('hides the badge for a session that is currently streaming', () => {
    render(
      <SessionItem
        session={session({ message_count: 14, last_seen_msg_count: 10, active_stream_id: 'st-1' })}
        isActive={false}
        onClick={() => {}}
      />
    );
    expect(badgeText()).toBeNull();
  });
});
