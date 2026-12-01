import { describe, it, expect, beforeEach } from 'vitest';
import { useSessionStore } from '@/stores/useSessionStore';
import type { Session, SessionListItem } from '@/types';

const listItem = (id: string, overrides: Partial<SessionListItem> = {}) =>
  ({
    session_id: id,
    title: `Title of ${id}`,
    created_at: 1700000000,
    pinned: false,
    message_count: 3,
    last_seen_msg_count: null,
    model: '@openrouter/claude-sonnet-4.5',
    workspace: '/tmp/ws',
    ...overrides,
  }) as SessionListItem;

function loadedState(sessions: SessionListItem[], currentSession: Session | null) {
  return {
    sessions,
    currentSessionId: currentSession?.session_id ?? null,
    currentSession,
    loading: false,
    error: null,
    pendingNewSession: null,
    pendingNewSessionPromoting: false,
    matchMessageId: null,
    delegateChildrenVersion: 0,
    gatewayOnline: false,
  };
}

describe('useSessionStore — selectSession optimistic currentSession (ms-level switch)', () => {
  beforeEach(() => {
    useSessionStore.setState({
      sessions: [],
      currentSessionId: null,
      currentSession: null,
      loading: false,
      error: null,
      pendingNewSession: null,
      matchMessageId: null,
    });
  });

  it('materializes currentSession from the sidebar row in the same tick', () => {
    const prev = { session_id: 'a', title: 'Session A', messages: [{ role: 'user', content: 'hi' }] } as Session;
    useSessionStore.setState(loadedState([listItem('a'), listItem('b')], prev));

    useSessionStore.getState().selectSession('b');

    const { currentSessionId, currentSession } = useSessionStore.getState();
    expect(currentSessionId).toBe('b');
    // Title/model/workspace available before GET /api/session returns —
    // this is what makes the topbar flip without waiting for the backend.
    expect(currentSession?.session_id).toBe('b');
    expect(currentSession?.title).toBe('Title of b');
    expect(currentSession?.model).toBe('@openrouter/claude-sonnet-4.5');
    expect(currentSession?.workspace).toBe('/tmp/ws');
  });

  it('copies subagent/readonly flags so the composer gate flips immediately', () => {
    useSessionStore.setState(
      loadedState(
        [
          listItem('main'),
          listItem('child', { is_subagent_session: true }),
          listItem('archived', { _readonly: true, _parent_session_id: 'main' }),
        ],
        { session_id: 'child', title: 'child', messages: [] } as Session,
      ),
    );

    // child → main: flags must clear without waiting for loadSession
    useSessionStore.getState().selectSession('main');
    expect(useSessionStore.getState().currentSession?.is_subagent_session).toBeFalsy();
    expect(useSessionStore.getState().currentSession?._readonly).toBeFalsy();

    // main → archived: readonly must be set immediately
    useSessionStore.getState().selectSession('archived');
    expect(useSessionStore.getState().currentSession?._readonly).toBe(true);
  });

  it('does not downgrade a fully-loaded currentSession on same-session reselect', () => {
    const full = {
      session_id: 'a',
      title: 'Loaded A',
      messages: [{ role: 'assistant', content: 'full payload' }],
    } as Session;
    useSessionStore.setState(loadedState([listItem('a', { title: 'Sidebar A' })], full));

    useSessionStore.getState().selectSession('a', null);

    const { currentSession } = useSessionStore.getState();
    expect(currentSession?.title).toBe('Loaded A');
    expect(currentSession?.messages).toHaveLength(1);
  });

  it('leaves currentSession untouched when the id is not in the list', () => {
    const prev = { session_id: 'a', title: 'Session A', messages: [] } as Session;
    useSessionStore.setState(loadedState([listItem('a')], prev));

    useSessionStore.getState().selectSession('unknown-sid');

    expect(useSessionStore.getState().currentSessionId).toBe('unknown-sid');
    // loadSession() will replace it; the stub builder must not fabricate one
    expect(useSessionStore.getState().currentSession?.session_id).toBe('a');
  });

  it('exits welcome state and swaps in the optimistic stub', () => {
    const placeholder = {
      session_id: 'new-local-x',
      title: 'Untitled',
      messages: [],
    } as Session;
    useSessionStore.setState({
      ...loadedState([listItem('b')], placeholder),
      pendingNewSession: placeholder,
    });

    useSessionStore.getState().selectSession('b');

    const state = useSessionStore.getState();
    expect(state.pendingNewSession).toBeNull();
    expect(state.currentSessionId).toBe('b');
    expect(state.currentSession?.session_id).toBe('b');
    expect(state.currentSession?.title).toBe('Title of b');
  });
});
