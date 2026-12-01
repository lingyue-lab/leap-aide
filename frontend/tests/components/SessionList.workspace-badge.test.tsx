import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import SessionList from '@/components/sidebar/SessionList';
import { useSessionStore } from '@/stores/useSessionStore';
import { useWorkspaceStore } from '@/stores/useWorkspaceStore';
import { setChatPanelActive } from '@/utils/panelTabs';

vi.mock('@/hooks/useSessionStreaming', () => ({
  useSessionStreaming: () => false,
}));

// SessionList mounts SessionSearchModal + M3Dialog; keep the network away.
// The fetch never settles, so the store's loadSessions() cannot overwrite
// the sessions seeded by the test.
global.fetch = vi.fn().mockImplementation(() => new Promise(() => {})) as never;

const groupUnreadCount = () => document.querySelectorAll('.sidebar-items-group-unread').length;

const groupUnreadPill = () => document.querySelector('.sidebar-items-group-unread');

const seed = (sessions: Array<Record<string, unknown>>) => {
  useSessionStore.setState({
    sessions: sessions as never,
    currentSessionId: null,
    currentSession: null,
  });
};

beforeEach(() => {
  setChatPanelActive(true);
  vi.mocked(global.fetch).mockClear();
  useWorkspaceStore.setState({
    workspaces: [{ name: 'ws', path: '/tmp/ws' }],
    workspacesLoaded: true,
  } as never);
  useSessionStore.setState({ sessions: [], currentSessionId: null, currentSession: null });
});

describe('SessionList — workspace group unread indicator', () => {
  it('shows the group indicator when a session in the group is unread', () => {
    seed([
      { session_id: 's1', title: 's1', created_at: 1, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 10 },
    ]);
    render(<SessionList />);
    expect(groupUnreadCount()).toBe(1);
  });

  it('hides the group indicator when every session in the group is read', () => {
    seed([
      { session_id: 's1', title: 's1', created_at: 1, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 14 },
    ]);
    render(<SessionList />);
    expect(groupUnreadCount()).toBe(0);
  });

  it('keeps the group indicator when another session in the same group is still unread', () => {
    // The group sorts its sessions by created_at DESCENDING, so the READ
    // session must be the newest: that puts it at group.sessions[0] and makes
    // this test fail against a first-session-only implementation.
    seed([
      { session_id: 's1', title: 's1', created_at: 2, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 14 },
      { session_id: 's2', title: 's2', created_at: 1, workspace: '/tmp/ws', message_count: 20, last_seen_msg_count: 10 },
    ]);
    render(<SessionList />);
    expect(groupUnreadCount()).toBe(1);
  });

  it('drops the group indicator once the unread session is marked as read', () => {
    seed([
      { session_id: 's1', title: 's1', created_at: 1, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 10 },
    ]);
    const { rerender } = render(<SessionList />);
    expect(groupUnreadCount()).toBe(1);

    useSessionStore.getState().updateSessionLastSeen('s1', 14);
    rerender(<SessionList />);
    expect(groupUnreadCount()).toBe(0);
  });

  it('does not count a streaming session as unread', () => {
    seed([
      { session_id: 's1', title: 's1', created_at: 1, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 10, active_stream_id: 'st-1' },
    ]);
    render(<SessionList />);
    expect(groupUnreadCount()).toBe(0);
  });

  it('renders the indicator as an ellipsis pill reusing the session badge class', () => {
    seed([
      { session_id: 's1', title: 's1', created_at: 1, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 10 },
    ]);
    render(<SessionList />);
    const pill = groupUnreadPill();
    expect(pill).not.toBeNull();
    // The visible content is an ellipsis, NOT a number: a number would be
    // indistinguishable from the session item's "+N" badge.
    expect(pill?.textContent).toBe('...');
    // The shared pill class is what gives it the badge look.
    expect(pill?.classList.contains('sidebar-item-unread')).toBe(true);
  });

  it('exposes the indicator to assistive tech instead of hiding it', () => {
    seed([
      { session_id: 's1', title: 's1', created_at: 1, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 10 },
    ]);
    render(<SessionList />);
    const pill = groupUnreadPill();
    expect(pill).not.toBeNull();
    // It carries text content now, so it must NOT be aria-hidden.
    expect(pill?.getAttribute('aria-hidden')).toBeNull();
    // ...and it needs an accessible name so a screen reader can convey it.
    expect(pill?.getAttribute('aria-label')).toBe('Unread messages');
    expect(screen.getByLabelText('Unread messages')).toBe(pill);
  });

  it('renders the indicator BEFORE the session count chip in the group header', () => {
    seed([
      { session_id: 's1', title: 's1', created_at: 1, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 10 },
    ]);
    render(<SessionList />);
    const header = document.querySelector('.sidebar-items-group-header');
    const pill = groupUnreadPill();
    const count = header?.querySelector('.sidebar-items-group-count');
    expect(header).not.toBeNull();
    expect(pill).not.toBeNull();
    expect(count).not.toBeNull();
    // The count chip must stay the right-most element of the header.
    const order = pill!.compareDocumentPosition(count!);
    expect(order & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // ...and the pill must be inside the group header, not somewhere else.
    expect(header!.contains(pill!)).toBe(true);
  });
});
