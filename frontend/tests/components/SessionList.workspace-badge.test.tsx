import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render } from '@testing-library/react';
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

const groupDotCount = () => document.querySelectorAll('.sidebar-items-group-dot').length;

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

describe('SessionList — workspace group unread dot', () => {
  it('shows the group dot when a session in the group is unread', () => {
    seed([
      { session_id: 's1', title: 's1', created_at: 1, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 10 },
    ]);
    render(<SessionList />);
    expect(groupDotCount()).toBe(1);
  });

  it('hides the group dot when every session in the group is read', () => {
    seed([
      { session_id: 's1', title: 's1', created_at: 1, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 14 },
    ]);
    render(<SessionList />);
    expect(groupDotCount()).toBe(0);
  });

  it('keeps the group dot when another session in the same group is still unread', () => {
    // The group sorts its sessions by created_at DESCENDING, so the READ
    // session must be the newest: that puts it at group.sessions[0] and makes
    // this test fail against a first-session-only implementation.
    seed([
      { session_id: 's1', title: 's1', created_at: 2, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 14 },
      { session_id: 's2', title: 's2', created_at: 1, workspace: '/tmp/ws', message_count: 20, last_seen_msg_count: 10 },
    ]);
    render(<SessionList />);
    expect(groupDotCount()).toBe(1);
  });

  it('drops the group dot once the unread session is marked as read', () => {
    seed([
      { session_id: 's1', title: 's1', created_at: 1, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 10 },
    ]);
    const { rerender } = render(<SessionList />);
    expect(groupDotCount()).toBe(1);

    useSessionStore.getState().updateSessionLastSeen('s1', 14);
    rerender(<SessionList />);
    expect(groupDotCount()).toBe(0);
  });

  it('does not count a streaming session as unread', () => {
    seed([
      { session_id: 's1', title: 's1', created_at: 1, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 10, active_stream_id: 'st-1' },
    ]);
    render(<SessionList />);
    expect(groupDotCount()).toBe(0);
  });

  it('renders the dot as a decorative element without text', () => {
    seed([
      { session_id: 's1', title: 's1', created_at: 1, workspace: '/tmp/ws', message_count: 14, last_seen_msg_count: 10 },
    ]);
    render(<SessionList />);
    const dot = document.querySelector('.sidebar-items-group-dot');
    expect(dot).not.toBeNull();
    expect(dot?.getAttribute('aria-hidden')).toBe('true');
    expect(dot?.textContent).toBe('');
  });
});
