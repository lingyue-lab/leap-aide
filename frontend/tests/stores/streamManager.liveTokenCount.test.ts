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

function state() {
  return StreamManager.getSessionStreamState(SESSION)!;
}

function messagesOf() {
  return state().messages;
}

function rowsWithCount() {
  return messagesOf().filter((m) => m._live_tokens !== undefined);
}

/** 4 ASCII characters count as one token. */
const TOK4 = 'abcd';

describe('streamManager — live token count', () => {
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

  it('counts the streamed text as it arrives, without any server-provided number', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });

    expect(state().liveTokens).toBe(2);
    const withCount = rowsWithCount();
    expect(withCount).toHaveLength(1);
    expect(withCount[0].role).toBe('assistant');
    expect(withCount[0]._live_tokens).toBe(2);
  });

  it('counts reasoning text into the same running total', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'reasoning', { text: TOK4 });
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });

    // Body and reasoning are one turn's output: the badge does not restart
    // when the model stops reasoning and starts writing.
    expect(state().liveTokens).toBe(2);
    expect(rowsWithCount()).toHaveLength(1);
    expect(rowsWithCount()[0]._live_tokens).toBe(2);
  });

  it('counts CJK characters as roughly one token each', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'reasoning', { text: '你好世界' });

    // Four Chinese characters read as four tokens, not one.
    expect(state().liveTokens).toBe(4);
  });

  it('accumulates fractional shares, so one-character deltas still add up', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    for (const ch of ['a', 'b', 'c', 'd']) {
      StreamManager.handleReplayEvent(SESSION, 'token', { text: ch });
    }

    // Four characters are one token. Rounding each delta up would give 4.
    expect(state().liveTokens).toBe(1);
  });

  it('mixes dense and sparse text in one delta', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'token', { text: '你好abcd' });

    // Two CJK characters plus four ASCII characters: 2 + 1.
    expect(state().liveTokens).toBe(3);
  });

  it('does not show a count on the tool card when text arrives mid-tool', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });
    StreamManager.handleReplayEvent(SESSION, 'tool', { tid: 't1', name: 'bash', args: {} });

    // The model can keep emitting while a tool runs. That text belongs to the
    // assistant's turn, not to the tool, so the tool card stays blank.
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });

    const toolRow = messagesOf().find((m) => m.role === 'tool')!;
    expect(toolRow._live_tokens).toBeUndefined();
  });

  it('shows no count on the tool card while the tool is still running', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'reasoning', { text: TOK4 });

    // The tool's output has not arrived, so the tool card must not inherit
    // the reasoning row's count.
    StreamManager.handleReplayEvent(SESSION, 'tool', { tid: 't1', name: 'bash', args: {} });

    const toolRow = messagesOf().find((m) => m.role === 'tool')!;
    expect(toolRow._live_tokens).toBeUndefined();
  });

  it('gives the tool card its own count once the result arrives', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'reasoning', { text: TOK4 });
    StreamManager.handleReplayEvent(SESSION, 'tool', { tid: 't1', name: 'bash', args: {} });

    // The tool output arrives in one shot: the count lands in a single
    // update, counting the tool's own output rather than the turn's total.
    StreamManager.handleReplayEvent(SESSION, 'tool_complete', { tid: 't1', output: 'x'.repeat(40) });

    const withCount = rowsWithCount();
    expect(withCount).toHaveLength(1);
    expect(withCount[0].role).toBe('tool');
    expect(withCount[0].tool_call_id).toBe('t1');
    expect(withCount[0]._live_tokens).toBe(10);
  });

  it('keeps the tool card count visible after the assistant replies again', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'tool', { tid: 't1', name: 'bash', args: {} });
    StreamManager.handleReplayEvent(SESSION, 'tool_complete', { tid: 't1', output: 'x'.repeat(40) });

    // A new assistant message starts: the tool row keeps its own final count
    // and the new row carries the running one.
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });

    const toolRow = messagesOf().find((m) => m.role === 'tool')!;
    expect(toolRow._live_tokens).toBe(10);
    // Both rows show a number now: the tool's own output and the assistant's
    // running count. Each is the count of its own content.
    const withCount = rowsWithCount();
    expect(withCount).toHaveLength(2);
    expect(withCount.find((m) => m.role === 'tool')!._live_tokens).toBe(10);
    expect(withCount.find((m) => m.role === 'assistant')!._live_tokens).toBe(1);
  });

  it('keeps the tool row final count after the tool completes', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });
    StreamManager.handleReplayEvent(SESSION, 'tool', { tid: 't1', name: 'bash', args: {} });

    StreamManager.handleReplayEvent(SESSION, 'tool_complete', { tid: 't1', output: 'x'.repeat(40) });

    const toolRow = messagesOf().find((m) => m.role === 'tool')!;
    expect(toolRow._live).toBe(false);
    // The finished tool keeps the count of its OWN output.
    expect(toolRow._live_tokens).toBe(10);
  });

  it('starts a fresh count for a new message and clears the previous row', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });

    StreamManager.handleReplayEvent(SESSION, 'message_start', {});

    // The finished row must lose its number, otherwise two cards would show one.
    expect(state().liveTokens).toBe(0);
    expect(rowsWithCount()).toHaveLength(0);

    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });
    const withCount = rowsWithCount();
    expect(withCount).toHaveLength(1);
    expect(withCount[0]).toBe(messagesOf()[messagesOf().length - 1]);
  });

  it('ignores a metering event that carries a token count', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });

    // The count is computed in the browser; a server-side figure must not
    // overwrite it, or the number would jump away from the rendered text.
    StreamManager.handleReplayEvent(SESSION, 'metering', { output_tokens: 999 });

    expect(state().liveTokens).toBe(1);
    expect(rowsWithCount()[0]._live_tokens).toBe(1);
  });

  it('clears every count when the turn ends', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });

    StreamManager.handleReplayEvent(SESSION, 'done', {});

    expect(state().liveTokens).toBe(0);
    expect(rowsWithCount()).toHaveLength(0);
  });
});
