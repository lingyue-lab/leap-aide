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

  it('keeps the badge on the card that is actually live when text arrives mid-tool', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });
    StreamManager.handleReplayEvent(SESSION, 'tool', { tid: 't1', name: 'bash', args: {} });
    expect(rowsWithCount()[0].role).toBe('tool');

    // The model can keep emitting while a tool runs: the number must move on
    // the tool card with it, not freeze on a stale copy there.
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });

    const withCount = rowsWithCount();
    expect(withCount).toHaveLength(1);
    expect(withCount[0].role).toBe('tool');
    expect(withCount[0]._live_tokens).toBe(2);
  });

  it('moves the count onto the running tool card at the tool event', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });
    StreamManager.handleReplayEvent(SESSION, 'tool', { tid: 't1', name: 'bash', args: {} });

    // Nothing streams while a tool runs, so the handoff has to happen here.
    const withCount = rowsWithCount();
    expect(withCount).toHaveLength(1);
    expect(withCount[0].role).toBe('tool');
    expect(withCount[0].tool_call_id).toBe('t1');
    expect(withCount[0]._live_tokens).toBe(1);
  });

  it('takes the count off the tool card as soon as the tool completes', async () => {
    await beginStream();
    StreamManager.handleReplayEvent(SESSION, 'message_start', {});
    StreamManager.handleReplayEvent(SESSION, 'token', { text: TOK4 });
    StreamManager.handleReplayEvent(SESSION, 'tool', { tid: 't1', name: 'bash', args: {} });
    expect(rowsWithCount()[0].role).toBe('tool');

    StreamManager.handleReplayEvent(SESSION, 'tool_complete', { tid: 't1', output: 'done' });

    const toolRow = messagesOf().find((m) => m.role === 'tool')!;
    expect(toolRow._live).toBe(false);
    // `_live: false` alone is not enough — the render gate never reads it.
    expect(toolRow._live_tokens).toBeUndefined();
    const withCount = rowsWithCount();
    expect(withCount).toHaveLength(1);
    expect(withCount[0].role).toBe('assistant');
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
