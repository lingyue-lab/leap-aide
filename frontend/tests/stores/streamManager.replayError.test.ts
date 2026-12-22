import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import * as StreamManager from '@/stores/streamManager';
import { useSessionStore } from '@/stores/useSessionStore';
import { useChatStore } from '@/stores/useChatStore';
import { showInfoCard, dismissInfoCard } from '@/components/dialogs/InfoCard';
import { wsManager } from '@/stores/wsManager';

// InfoCard is mocked so we can assert the error card text without mounting
// the chat UI; wsManager is mocked so no WebSocket is opened.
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

const SESSION = 'sess-replay-error';

async function beginStream(): Promise<void> {
  useSessionStore.setState({ currentSessionId: SESSION, currentSession: null });
  useChatStore.setState({
    messages: [{ role: 'user', content: 'hi', timestamp: 1 } as never],
    busy: true,
  });
  await StreamManager.startSessionStream(SESSION, 'stream-1');
}

describe('streamManager — replay error frames surface the backend message (#168)', () => {
  beforeEach(() => {
    vi.mocked(showInfoCard).mockClear();
    vi.mocked(dismissInfoCard).mockClear();
    vi.mocked(wsManager.clearSubscription).mockClear();
  });

  afterEach(() => {
    StreamManager.stopBackgroundStream(SESSION);
    StreamManager.clearSessionStream(SESSION);
    useSessionStore.setState({ currentSessionId: null, currentSession: null });
    useChatStore.setState({ messages: [], busy: false });
  });

  it('shows the backend real message for a replay error frame', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'error', { message: 'max subscriptions exceeded' });
    expect(showInfoCard).toHaveBeenCalledTimes(1);
    const [, content] = vi.mocked(showInfoCard).mock.calls[0];
    expect(content).toContain('max subscriptions exceeded');
    expect(content).not.toContain('Connection lost');
    const state = StreamManager.getSessionStreamState(SESSION);
    expect(state!.error).toContain('max subscriptions exceeded');
    expect(wsManager.clearSubscription).toHaveBeenCalledWith(SESSION);
  });

  it('falls back to Stream error when the error frame carries no usable message', async () => {
    for (const payload of [{}, null, undefined, { message: '   ' }]) {
      vi.mocked(showInfoCard).mockClear();
      await beginStream();
      StreamManager.handleReplayEvent(SESSION, 'error', payload);
      const [, content] = vi.mocked(showInfoCard).mock.calls[0];
      expect(content).toContain('Stream error');
      expect(content).not.toContain('Connection lost');
    }
  });

  it('clears the subscription when a cancel frame ends the stream', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'cancel', {});
    expect(wsManager.clearSubscription).toHaveBeenCalledWith(SESSION);
  });
});
