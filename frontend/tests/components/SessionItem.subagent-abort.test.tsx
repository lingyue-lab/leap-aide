/**
 * The sidebar's per-subagent abort button (issue #121 follow-up).
 *
 * The button's visibility comes from the polled `streaming` flag, NOT from
 * useSessionStreaming: that hook reads frontend memory only, so after a
 * page reload it is false for a child that is still running — which is
 * exactly the scenario this feature exists for.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, fireEvent } from '@testing-library/react';
import SessionItem from '@/components/sidebar/SessionItem';
import { useSessionStore } from '@/stores/useSessionStore';
import type { SessionListItem, DelegateChildSession } from '@/types';

// useSessionStreaming reads WebSocket / notify state — neither exists in
// jsdom. Stub it so SessionItem's import chain resolves without crashing.
vi.mock('@/hooks/useSessionStreaming', () => ({
  useSessionStreaming: () => false,
}));

const fakeSession = (overrides: Partial<SessionListItem> = {}): SessionListItem => ({
  session_id: 's1',
  title: 'normal title',
  created_at: 0,
  ...overrides,
} as SessionListItem);

const fakeChild = (overrides: Partial<DelegateChildSession> = {}): DelegateChildSession => ({
  id: 'child-1',
  title: 'Subagent Task',
  started_at: 0,
  ...overrides,
} as DelegateChildSession);

beforeEach(() => {
  useSessionStore.setState({
    sessions: [],
    currentSessionId: null,
    currentSession: null,
  });
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

/**
 * Render a parent session with its delegate list expanded.
 *
 * The delegate section is collapsed by default: it renders only when
 * `session._has_delegate_children` is set (the badge) AND the user has
 * clicked that badge (SessionItem.tsx:359-371, 544-559).  The tests below
 * therefore expand it first.
 */
const renderExpanded = (
  children: DelegateChildSession[],
  onClick: () => void = () => {},
) => {
  const view = render(
    <SessionItem
      session={fakeSession({ _has_delegate_children: true, _delegate_children_count: children.length })}
      isActive={false}
      onClick={onClick}
      delegateChildren={children}
    />
  );
  const badge = document.querySelector('.sidebar-item-delegate-badge') as HTMLElement;
  fireEvent.click(badge);
  return view;
};

describe('SessionItem — per-subagent abort button', () => {
  it('shows the abort button only while the child is streaming', () => {
    const { rerender } = renderExpanded([fakeChild({ streaming: true })]);
    expect(document.querySelector('.sidebar-item-child-abort')).not.toBeNull();

    rerender(
      <SessionItem
        session={fakeSession({ _has_delegate_children: true, _delegate_children_count: 1 })}
        isActive={false}
        onClick={() => {}}
        delegateChildren={[fakeChild({ streaming: false })]}
      />
    );
    expect(document.querySelector('.sidebar-item-child-abort')).toBeNull();
  });

  it('hides the abort button when the streaming flag is absent', () => {
    renderExpanded([fakeChild()]);
    expect(document.querySelector('.sidebar-item-child-abort')).toBeNull();
  });

  it('shows the button even when useSessionStreaming is false', () => {
    // useSessionStreaming is stubbed to false for every session above, so a
    // visible button proves the visibility source is the polled flag.
    renderExpanded([fakeChild({ streaming: true })]);
    expect(document.querySelector('.sidebar-item-child-abort')).not.toBeNull();
  });

  it('does not trigger the row click when the abort button is pressed', () => {
    const rowClick = vi.fn();
    renderExpanded([fakeChild({ streaming: true })], rowClick);
    const button = document.querySelector('.sidebar-item-child-abort') as HTMLElement;
    fireEvent.click(button);
    expect(rowClick).not.toHaveBeenCalled();
  });

  it('posts the abort request for the child and ignores a failed abort', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ ok: true, aborted: false, child_session_id: 'child-1' }),
    });
    vi.stubGlobal('fetch', fetchMock);

    renderExpanded([fakeChild({ streaming: true })]);
    const button = document.querySelector('.sidebar-item-child-abort') as HTMLElement;
    fireEvent.click(button);

    await vi.waitFor(() => {
      expect(fetchMock).toHaveBeenCalled();
    });
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toContain('/api/sessions/child-1/abort');
    expect(init?.method).toBe('POST');
  });
});
