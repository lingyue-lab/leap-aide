import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import * as StreamManager from '@/stores/streamManager';
import { useSessionStore } from '@/stores/useSessionStore';
import { useChatStore } from '@/stores/useChatStore';
import type { Message } from '@/types';

vi.mock('@/components/dialogs/InfoCard', () => ({
  showInfoCard: vi.fn(),
  dismissInfoCard: vi.fn(),
}));
vi.mock('@/stores/wsManager', () => ({
  wsManager: {
    connectSession: vi.fn(() => () => {}),
    clearSubscription: vi.fn(),
    disconnectSession: vi.fn(),
    disconnect: vi.fn(),
    ensureConnected: vi.fn(),
  },
}));

const SESSION = 'sess-replay-resume';

/** Simulate a WebSocket reconnect replaying the whole turn from its first event. */
function replayWholeTurn(ts: number, tokens: string[]): void {
  StreamManager.handleReplayEvent(SESSION, 'replay_start', null);
  StreamManager.handleReplayEvent(SESSION, 'message_start', { ts });
  for (const text of tokens) {
    StreamManager.handleReplayEvent(SESSION, 'token', { text });
  }
  StreamManager.handleReplayEvent(SESSION, 'replay_end', null);
}

function state() {
  return StreamManager.getSessionStreamState(SESSION)!;
}

describe('streamManager — replay after a mid-turn WebSocket reconnect', () => {
  beforeEach(() => {
    useSessionStore.setState({ currentSessionId: SESSION, currentSession: null });
    useChatStore.setState({ messages: [], busy: false });
  });

  afterEach(() => {
    StreamManager.stopBackgroundStream(SESSION);
    StreamManager.clearSessionStream(SESSION);
    useSessionStore.setState({ currentSessionId: null, currentSession: null });
    useChatStore.setState({ messages: [], busy: false });
  });

  it('does not duplicate the current turn when the replay restarts from its first event', async () => {
    const seed: Message[] = [{ role: 'user', content: 'hi', timestamp__webui: 1 }];
    useChatStore.setState({ messages: seed, busy: true });
    await StreamManager.startSessionStream(SESSION, 'stream-1');

    // Live subscription: the turn starts producing output.
    replayWholeTurn(2, ['hello']);

    // WebSocket drops and reconnects mid-turn. The backend replays the turn
    // from message_start, while the buffer already holds the pre-disconnect
    // output. The replay must rebuild that output, not append a second copy.
    replayWholeTurn(2, ['hello', ' world']);

    expect(state().messages.map((m) => m.role)).toEqual(['user', 'assistant']);
    expect(state().messages[1].content).toBe('hello world');
  });

  it('keeps the pending user bubble as part of the reconnect seed baseline', async () => {
    const existing: Message[] = [
      { role: 'user', content: 'prev', timestamp__webui: 1 },
      { role: 'assistant', content: 'answer', timestamp__webui: 2 },
    ];
    useChatStore.setState({ messages: existing, busy: true });
    await StreamManager.reconnectStream(SESSION, 'stream-1', 'hi', existing);

    replayWholeTurn(3, ['partial']);
    replayWholeTurn(3, ['full answer']);

    expect(state().messages.map((m) => m.role)).toEqual([
      'user', 'assistant', 'user', 'assistant',
    ]);
    expect(state().messages[2].content).toBe('hi');
    expect(state().messages[3].content).toBe('full answer');
  });
});
