import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, act, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import ChatInterface from '@/components/chat/ChatInterface';
import { showInfoCard } from '@/components/dialogs/InfoCard';
import { useSessionStore } from '@/stores/useSessionStore';
import { useChatStore } from '@/stores/useChatStore';

vi.mock('@/components/chat/ChatMessages', async () => {
  const React = await import('react');
  return {
    default: React.forwardRef((props: { messages: Array<{ role: string; content: unknown }> }, _ref) => (
      <div data-testid="messages">
        {props.messages.map((m, i) => (
          <span key={i} data-role={m.role}>{String(m.content)}</span>
        ))}
      </div>
    )),
  };
});
vi.mock('@/components/chat/ChatComposer', () => ({ default: () => <div data-testid="composer" /> }));
vi.mock('@/components/chat/QueueStatusBar', () => ({ default: () => null }));
vi.mock('@/components/chat/GoalStatusBar', () => ({ default: () => null }));
vi.mock('@/components/dialogs/InfoCard', () => ({
  default: () => null,
  setInfoCardCurrentSessionId: vi.fn(),
  onInfoCardVisibleChange: vi.fn(() => () => {}),
  showInfoCard: vi.fn(),
}));
vi.mock('@/components/dialogs/ApprovalCard', () => ({
  default: () => null,
  setApprovalCardCurrentSessionId: vi.fn(),
  onApprovalCardVisibleChange: vi.fn(() => () => {}),
}));
vi.mock('@/components/dialogs/ClarifyCard', () => ({
  default: () => null,
  setClarifyCardCurrentSessionId: vi.fn(),
  onClarifyCardVisibleChange: vi.fn(() => () => {}),
}));
vi.mock('@/components/dialogs/BackgroundTaskCard', () => ({
  default: () => null,
  setBgTaskCardCurrentSessionId: vi.fn(),
  onBackgroundTaskCardVisibleChange: vi.fn(() => () => {}),
}));
vi.mock('@/hooks/useChatStream', () => ({
  useChatStream: () => ({ startStream: vi.fn(), cancelStream: vi.fn() }),
}));
vi.mock('@/hooks/useModeSync', () => ({ useModeSync: () => {} }));
vi.mock('@/stores/useModeStore', () => ({
  useModeStore: { getState: () => ({ loadMode: vi.fn() }) },
}));
vi.mock('@/stores/wsManager', () => ({
  wsManager: { ensureConnected: vi.fn() },
}));
vi.mock('@/stores/streamManager', () => ({
  getSessionStreamState: vi.fn(() => null),
  reconnectStream: vi.fn(),
}));
vi.mock('@/services/api', () => ({
  chatService: { checkStreamStatus: vi.fn(async () => ({ active: false })) },
}));
vi.mock('@/utils/sessionSeen', () => ({ markSessionSeen: vi.fn() }));

const A = 'aaaaaaaaaaaa';
const C = 'cccccccccccc';
const A_MSGS = [
  { role: 'user', content: 'question-a' },
  { role: 'assistant', content: 'answer-a' },
];
const C_MSGS = [
  { role: 'user', content: 'question-c' },
  { role: 'assistant', content: 'answer-c' },
];

interface Pending {
  sid: string;
  resolve: (body: unknown) => void;
  reject: (error: Error) => void;
}
let pending: Pending[] = [];

function installFetchMock() {
  pending = [];
  (globalThis as any).fetch = vi.fn((url: string) => {
    const sid = new URL(url, 'http://localhost').searchParams.get('session_id')!;
    return new Promise((resolve, reject) => {
      pending.push({
        sid,
        resolve: (session: unknown) =>
          resolve({ ok: true, json: async () => ({ session }) }),
        reject,
      });
    });
  });
}

function getPending(sid: string) {
  const matches = pending.filter((p) => p.sid === sid);
  return matches[matches.length - 1];
}

function countPending(sid: string) {
  return pending.filter((p) => p.sid === sid).length;
}

function row(sid: string, title: string) {
  return { session_id: sid, title, created_at: 1, message_count: 2 };
}

function Harness() {
  const sid = useSessionStore((s) => s.currentSessionId);
  return (
    <MemoryRouter>
      <ChatInterface sessionId={sid} />
    </MemoryRouter>
  );
}

function renderedMessages() {
  return Array.from(document.querySelectorAll('[data-testid="messages"] [data-role]'))
    .map((el) => el.textContent);
}

/** Record the message-area loading overlay state emitted by ChatInterface. */
function trackLoading() {
  const events: boolean[] = [];
  const handler = (e: Event) => events.push(Boolean((e as CustomEvent).detail));
  window.addEventListener('hermes:session-loading', handler);
  return {
    events,
    last: () => events[events.length - 1],
    stop: () => window.removeEventListener('hermes:session-loading', handler),
  };
}

describe('ChatInterface — switching away during a session load', () => {
  beforeEach(() => {
    installFetchMock();
    vi.mocked(showInfoCard).mockClear();
    useChatStore.setState({ _sessionCache: new Map() } as never);
    useChatStore.getState().reset();
    useSessionStore.setState({
      sessions: [row(A, 'Session A'), row(C, 'Session C')] as never,
      currentSessionId: null,
      currentSession: null,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('still loads the session when returning after the first load was interrupted', async () => {
    const loading = trackLoading();
    render(<Harness />);

    // 1. Switch to A; the load hangs (main area shows the spinner).
    await act(async () => {
      useSessionStore.getState().selectSession(A);
    });
    expect(getPending(A)).toBeTruthy();

    // 2. Switch to C while A is still loading. A's response lands late and
    //    is discarded by the stale guard.
    await act(async () => {
      useSessionStore.getState().selectSession(C);
    });
    await act(async () => {
      getPending(A)!.resolve({ session_id: A, title: 'Session A', messages: A_MSGS });
    });
    await act(async () => {
      getPending(C)!.resolve({ session_id: C, title: 'Session C', messages: C_MSGS });
    });
    await waitFor(() => {
      expect(renderedMessages()).toContain('answer-c');
    });

    // 3. Switch back to A. A's cached slice is empty, so a fresh load runs.
    await act(async () => {
      useSessionStore.getState().selectSession(A);
    });
    expect(countPending(A)).toBe(2);
    // The empty cache must not dismiss the spinner: it has to stay up until
    // refreshFromBackend applies the loaded history.
    expect(loading.last()).toBe(true);

    await act(async () => {
      getPending(A)!.resolve({ session_id: A, title: 'Session A', messages: A_MSGS });
    });

    await waitFor(() => {
      expect(renderedMessages()).toContain('answer-a');
    });
    expect(loading.last()).toBe(false);
    loading.stop();
  });

  it('retries the returning load and shows the history when the retry succeeds', async () => {
    render(<Harness />);

    await act(async () => {
      useSessionStore.getState().selectSession(A);
    });
    await act(async () => {
      useSessionStore.getState().selectSession(C);
    });
    await act(async () => {
      getPending(C)!.resolve({ session_id: C, title: 'Session C', messages: C_MSGS });
    });
    await waitFor(() => {
      expect(renderedMessages()).toContain('answer-c');
    });

    await act(async () => {
      useSessionStore.getState().selectSession(A);
    });
    const attemptsBefore = countPending(A);

    // The returning load fails once; loadSession retries internally and the
    // retry lands with the full history.
    await act(async () => {
      getPending(A)!.reject(new Error('network down'));
    });
    await waitFor(() => expect(countPending(A)).toBe(attemptsBefore + 1), { timeout: 4000 });

    await act(async () => {
      getPending(A)!.resolve({ session_id: A, title: 'Session A', messages: A_MSGS });
    });

    await waitFor(() => {
      expect(renderedMessages()).toContain('answer-a');
    }, { timeout: 4000 });
    expect(showInfoCard).not.toHaveBeenCalled();
  });

  it('surfaces an error instead of a permanent blank when both load attempts fail', async () => {
    render(<Harness />);

    await act(async () => {
      useSessionStore.getState().selectSession(A);
    });
    await act(async () => {
      useSessionStore.getState().selectSession(C);
    });
    await act(async () => {
      getPending(C)!.resolve({ session_id: C, title: 'Session C', messages: C_MSGS });
    });
    await waitFor(() => {
      expect(renderedMessages()).toContain('answer-c');
    });

    await act(async () => {
      useSessionStore.getState().selectSession(A);
    });
    const attemptsBefore = countPending(A);

    await act(async () => {
      getPending(A)!.reject(new Error('network down'));
    });
    await waitFor(() => expect(countPending(A)).toBe(attemptsBefore + 1), { timeout: 4000 });
    await act(async () => {
      getPending(A)!.reject(new Error('network down'));
    });

    await waitFor(() => {
      expect(showInfoCard).toHaveBeenCalledWith(
        A,
        expect.stringContaining('Failed to load'),
      );
    }, { timeout: 4000 });
    expect(renderedMessages()).toEqual([]);
  });

  it('dismisses the switch overlay immediately when the restored cache has history', async () => {
    const loading = trackLoading();
    render(<Harness />);

    await act(async () => {
      useSessionStore.getState().selectSession(C);
    });
    await act(async () => {
      getPending(C)!.resolve({ session_id: C, title: 'Session C', messages: C_MSGS });
    });
    await waitFor(() => {
      expect(renderedMessages()).toContain('answer-c');
    });

    // Leave C for A (A's load stays pending), then return to C.
    await act(async () => {
      useSessionStore.getState().selectSession(A);
    });
    await act(async () => {
      useSessionStore.getState().selectSession(C);
    });

    await waitFor(() => {
      expect(renderedMessages()).toContain('answer-c');
    });
    // Cached history is on screen instantly, so the overlay comes off at once.
    expect(loading.last()).toBe(false);
    loading.stop();
  });
});
