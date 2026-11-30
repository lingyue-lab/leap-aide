import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import * as StreamManager from '@/stores/streamManager';
import { useSessionStore } from '@/stores/useSessionStore';
import { useChatStore } from '@/stores/useChatStore';
import { showInfoCard, dismissInfoCard } from '@/components/dialogs/InfoCard';
import { wsManager } from '@/stores/wsManager';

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

const SESSION = 'sess-live-tokens';

async function beginStream(): Promise<void> {
  useSessionStore.setState({ currentSessionId: SESSION, currentSession: null });
  useChatStore.setState({
    messages: [{ role: 'user', content: 'hi', timestamp: 1 } as never],
    busy: true,
  });
  await StreamManager.startSessionStream(SESSION, 'stream-1');
}

function messagesOf() {
  const state = StreamManager.getSessionStreamState(SESSION)!;
  return state.messages;
}

function rowsWithCount() {
  return messagesOf().filter((m) => m._live_tokens !== undefined);
}

describe('streamManager — live token count attribution', () => {
  beforeEach(() => {
    vi.mocked(showInfoCard).mockClear();
    vi.mocked(dismissInfoCard).mockClear();
  });

  afterEach(() => {
    StreamManager.stopBackgroundStream(SESSION);
    StreamManager.clearSessionStream(SESSION);
    useSessionStore.setState({ currentSessionId: null, currentSession: null });
    useChatStore.setState({ messages: [], busy: false });
  });

  it('attaches output_tokens to the message that is currently being generated', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'reasoning', { text: 'thinking' });

    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 42 });

    const state = StreamManager.getSessionStreamState(SESSION)!;
    expect(state.liveTokens).toBe(42);
    // Only one row carries the count.
    expect(rowsWithCount()).toHaveLength(1);
    expect(rowsWithCount()[0]._live_tokens).toBe(42);
  });

  it('keeps the previous count when a metering event carries no output_tokens', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 42 });

    // The 1 Hz ticker and the post-done snapshot have no counts.
    StreamManager.handleReplayEvent(SESSION, 'metering', { tps: 30.1, active: 1 });

    const state = StreamManager.getSessionStreamState(SESSION)!;
    expect(state.liveTokens).toBe(42);
    expect(rowsWithCount()).toHaveLength(1);
    expect(rowsWithCount()[0]._live_tokens).toBe(42);
  });

  it('moves the count from the assistant message onto the tool message', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 42 });

    StreamManager.handleReplayEvent(SESSION, 'tool', { tid: 't1', name: 'bash', args: {} });
    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 50 });

    const withCount = rowsWithCount();
    expect(withCount).toHaveLength(1);
    expect(withCount[0].role).toBe('tool');
    expect(withCount[0]._live_tokens).toBe(50);
  });

  it('moves the count off the tool message once the tool completes', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'tool', { tid: 't1', name: 'bash', args: {} });
    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 50 });

    StreamManager.handleReplayEvent(SESSION, 'tool_complete', { tid: 't1', output: 'done' });
    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 60 });

    const withCount = rowsWithCount();
    expect(withCount).toHaveLength(1);
    expect(withCount[0].role).toBe('assistant');
    expect(withCount[0]._live_tokens).toBe(60);
  });

  it('moves the count onto the tool row at the tool event, with no metering', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 42 });

    // The backend sends no count-carrying metering while a tool executes —
    // only the 1 Hz ticker, which carries no counts — so attribution has to
    // happen on the tool event itself.
    StreamManager.handleReplayEvent(SESSION, 'tool', { tid: 't1', name: 'bash', args: {} });

    const withCount = rowsWithCount();
    expect(withCount).toHaveLength(1);
    expect(withCount[0].role).toBe('tool');
    expect(withCount[0].tool_call_id).toBe('t1');
    expect(withCount[0]._live_tokens).toBe(42);
  });

  it('removes the count from the finished tool row with no metering', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 42 });
    StreamManager.handleReplayEvent(SESSION, 'tool', { tid: 't1', name: 'bash', args: {} });
    expect(rowsWithCount()[0].role).toBe('tool');

    StreamManager.handleReplayEvent(SESSION, 'tool_complete', { tid: 't1', output: 'done' });

    const toolRow = messagesOf().find((m) => m.role === 'tool')!;
    expect(toolRow._live).toBe(false);
    // `_live: false` alone is not enough: the render gate never reads it.
    expect(toolRow._live_tokens).toBeUndefined();
    // The count is not lost — it returns to the still-live assistant row.
    const withCount = rowsWithCount();
    expect(withCount).toHaveLength(1);
    expect(withCount[0].role).toBe('assistant');
    expect(withCount[0]._live_tokens).toBe(42);
  });

  it('never puts the count on a historical assistant row', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 42 });
    // A second assistant message starts; the first one keeps _live === true.
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});

    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 43 });

    const withCount = rowsWithCount();
    expect(withCount).toHaveLength(1);
    // The LAST message owns the count, not the earlier assistant row.
    expect(withCount[0]).toBe(messagesOf()[messagesOf().length - 1]);
  });

  it('clears every count when the turn ends', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 42 });

    StreamManager.handleReplayEvent(SESSION, 'done', {});

    const state = StreamManager.getSessionStreamState(SESSION)!;
    expect(state.liveTokens).toBe(0);
    expect(rowsWithCount()).toHaveLength(0);
  });

  it('keeps the messages array reference stable when the count does not change', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 42 });

    const before = messagesOf();
    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 42 });
    const after = messagesOf();

    expect(after).toBe(before);
  });
});
