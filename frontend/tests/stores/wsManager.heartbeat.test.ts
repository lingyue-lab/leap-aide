/**
 * Heartbeat behaviour of the wsManager singleton.
 *
 * Pins the two defects behind the user report: with a main session and a
 * delegated child both active, cancelling main stopped the child's stream
 * delivery too — switching to the child showed no streaming indicator and
 * no scrolling messages until a hard refresh.
 *
 *  1. Epoch-0: `lastMessageTime` started at 0, so the staleness check
 *     `now - lastMessageTime > HEARTBEAT_INTERVAL * 2` held until the
 *     first message ever arrived — a freshly opened connection was
 *     judged dead on its first heartbeat tick.
 *  2. Close-without-probe: the stale branch closed the socket without
 *     ever sending a ping, so the backend's pong could never vouch for
 *     the connection before it was torn down.
 *
 * All timing uses fake timers; no test waits real seconds.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

type WsManagerModule = typeof import('@/stores/wsManager');
let wsManager: WsManagerModule['wsManager'];

const TICK = 30000; // HEARTBEAT_INTERVAL in wsManager.ts

class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readonly url: string;
  readyState: number = FakeWebSocket.CONNECTING;
  /** Every frame sent, with the fake-clock time it went out. */
  readonly sent: Array<{ at: number; msg: Record<string, any> }> = [];
  closeCalls = 0;
  /** Every effective close(), with the code/reason the caller passed. */
  closeHistory: Array<{ code: number; reason: string }> = [];
  onopen: ((ev: unknown) => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onclose: ((ev: { code: number; reason: string; wasClean: boolean }) => void) | null = null;
  onerror: ((ev: unknown) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send(data: string): void {
    this.sent.push({ at: Date.now(), msg: JSON.parse(data) });
  }

  // Mirrors the browser: a local close() completes the handshake with the
  // code/reason the caller passed (defaults 1000/'') — recorded in
  // closeHistory — reports wasClean true, and is a no-op on an
  // already-closed socket. Crucially, onclose does NOT echo back the
  // reason this side sent: event.reason carries the reason RECEIVED from
  // the peer, which is empty when we initiate the close.
  close(code = 1000, reason = ''): void {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    this.closeCalls += 1;
    this.closeHistory.push({ code, reason });
    this.onclose?.({ code, reason: '', wasClean: true });
  }

  /** Server-initiated / abnormal drop (e.g. half-open TCP): the close
   *  handshake never completes, so onclose reports wasClean false. */
  drop(code = 1006): void {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.({ code, reason: '', wasClean: false });
  }

  simulateOpen(): void {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.({});
  }

  simulateMessage(msg: Record<string, any>): void {
    this.onmessage?.({ data: JSON.stringify(msg) });
  }

  pingTimes(): number[] {
    return this.sent.filter((s) => s.msg.type === 'ping').map((s) => s.at);
  }

  get pingCount(): number {
    return this.pingTimes().length;
  }
}

const originalWebSocket = globalThis.WebSocket;

beforeEach(async () => {
  vi.resetModules();
  FakeWebSocket.instances = [];
  (globalThis as any).WebSocket = FakeWebSocket;
  vi.spyOn(console, 'log').mockImplementation(() => {});
  vi.spyOn(console, 'warn').mockImplementation(() => {});
  vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.useFakeTimers({
    toFake: ['setInterval', 'clearInterval', 'setTimeout', 'clearTimeout', 'Date'],
  });
  ({ wsManager } = await import('@/stores/wsManager'));
});

afterEach(() => {
  wsManager.disconnect(); // stop heartbeat/reconnect timers on the fake clock
  vi.useRealTimers();
  vi.restoreAllMocks();
  (globalThis as any).WebSocket = originalWebSocket;
});

describe('wsManager heartbeat — staleness epoch', () => {
  it('does not judge a freshly opened connection as stale before any message arrives', () => {
    wsManager.connect();
    const ws = FakeWebSocket.instances[0];
    ws.simulateOpen();

    // First tick: 30s of silence from a connection that just opened.
    vi.advanceTimersByTime(TICK);
    expect(ws.closeCalls).toBe(0);
    expect(ws.pingCount).toBe(1); // healthy cadence ping, not a teardown

    // Second tick: 60s since open, still nothing — must stay healthy.
    vi.advanceTimersByTime(TICK);
    expect(ws.closeCalls).toBe(0);
    expect(ws.pingCount).toBe(2);
  });

  it('restarts the staleness epoch when the connection is re-established', () => {
    wsManager.connect();
    const first = FakeWebSocket.instances[0];
    first.simulateOpen();

    // The connection drops abnormally; a reconnect follows after backoff.
    first.drop(1006);
    vi.advanceTimersByTime(3000); // RECONNECT_DELAYS[0]
    const second = FakeWebSocket.instances[1];
    expect(second).toBeDefined();
    second.simulateOpen();

    // 90s of silence on the NEW socket: healthy at 30s/60s, probe at 90s.
    vi.advanceTimersByTime(3 * TICK);
    expect(second.closeCalls).toBe(0);
    expect(second.pingCount).toBe(3);

    // Probe went unanswered for a full interval: only now close.
    vi.advanceTimersByTime(TICK);
    expect(second.closeCalls).toBe(1);
  });
});

describe('wsManager heartbeat — probe before teardown', () => {
  it('sends a ping probe before closing a connection that went silent', () => {
    wsManager.connect();
    const ws = FakeWebSocket.instances[0];
    ws.simulateOpen();
    const openedAt = Date.now();
    ws.simulateMessage({ channel: 'notify', event: 'heartbeat.seed', data: {} });

    // 90s since the last message: the first stale tick must probe,
    // not tear the connection down.
    vi.advanceTimersByTime(3 * TICK);
    expect(ws.closeCalls).toBe(0);
    expect(ws.pingTimes()).toContain(openedAt + 3 * TICK);

    // The probe went unanswered for a full interval: now close.
    vi.advanceTimersByTime(TICK);
    expect(ws.closeCalls).toBe(1);
  });

  it('keeps the connection when the probe is answered with a pong', () => {
    wsManager.connect();
    const ws = FakeWebSocket.instances[0];
    ws.simulateOpen();
    const openedAt = Date.now();
    ws.simulateMessage({ channel: 'notify', event: 'heartbeat.seed', data: {} });

    // First stale tick → probe goes out instead of a close.
    vi.advanceTimersByTime(3 * TICK);
    expect(ws.closeCalls).toBe(0);

    // The backend answers the probe: any inbound message proves liveness.
    ws.simulateMessage({ type: 'pong' });
    vi.advanceTimersByTime(2 * TICK);
    expect(ws.closeCalls).toBe(0);

    // Silence resumes: the next stale tick probes again, still no close.
    vi.advanceTimersByTime(TICK);
    expect(ws.closeCalls).toBe(0);
    expect(ws.pingTimes()).toContain(openedAt + 6 * TICK);
  });
});

describe('wsManager heartbeat — ping cadence', () => {
  it('keeps exactly one ping per interval while messages flow', () => {
    wsManager.connect();
    const ws = FakeWebSocket.instances[0];
    ws.simulateOpen();
    ws.simulateMessage({ channel: 'notify', event: 'heartbeat.seed', data: {} });

    for (let i = 0; i < 4; i++) {
      vi.advanceTimersByTime(TICK);
      ws.simulateMessage({ channel: 'notify', event: `tick-${i}`, data: {} });
    }

    expect(ws.pingCount).toBe(4);
    expect(ws.closeCalls).toBe(0);
  });
});

/** Flattened console output captured by the spies set up in beforeEach. */
function consoleLines(): string[] {
  return [console.log, console.warn, console.error].flatMap((fn) =>
    vi.mocked(fn).mock.calls.map((call) => call.map(String).join(' '))
  );
}

describe('wsManager close diagnostics — onclose fields', () => {
  it('logs code, reason and wasClean on an abnormal drop', () => {
    wsManager.connect();
    const ws = FakeWebSocket.instances[0];
    ws.simulateOpen();
    ws.drop(1006);

    const line = consoleLines().find((l) => l.includes('Disconnected'));
    expect(line).toBeDefined();
    expect(line).toContain('code=1006');
    expect(line).toContain('reason=(none)');
    expect(line).toContain('wasClean=false');
  });
});

describe('wsManager close diagnostics — close reason markers', () => {
  it('marks the close issued when _doConnect replaces the existing socket', () => {
    wsManager.connect();
    const first = FakeWebSocket.instances[0];
    first.simulateOpen();

    // A second connect() while connected replaces the live socket.
    wsManager.connect();

    expect(first.closeHistory).toEqual([
      { code: 1000, reason: 'replacing socket during connect' },
    ]);
    const lines = consoleLines();
    expect(lines).toContain('[WsManager] closing: reason=replacing socket during connect');
    // event.reason carries the reason RECEIVED from the peer; for a
    // locally initiated close this backend replies with an empty reason,
    // so the call site is named by the closing: line asserted above.
    const disconnected = lines.find((l) => l.includes('Disconnected'));
    expect(disconnected).toContain('code=1000');
    expect(disconnected).toContain('reason=(none)');
    expect(disconnected).toContain('wasClean=true');
  });

  it('marks the close issued by the unanswered heartbeat probe', () => {
    wsManager.connect();
    const ws = FakeWebSocket.instances[0];
    ws.simulateOpen();
    ws.simulateMessage({ channel: 'notify', event: 'heartbeat.seed', data: {} });

    // First stale tick probes instead of closing; the next tick closes.
    vi.advanceTimersByTime(3 * TICK);
    expect(ws.closeCalls).toBe(0);
    vi.advanceTimersByTime(TICK);

    expect(ws.closeHistory).toEqual([
      { code: 1000, reason: 'heartbeat probe unanswered' },
    ]);
    const lines = consoleLines();
    expect(lines).toContain('[WsManager] closing: reason=heartbeat probe unanswered');
    const disconnected = lines.find((l) => l.includes('Disconnected'));
    expect(disconnected).toContain('reason=(none)');
    expect(disconnected).toContain('wasClean=true');
  });

  it('marks the close issued on the page-unload path', () => {
    wsManager.connect();
    const ws = FakeWebSocket.instances[0];
    ws.simulateOpen();

    // closeAllStreams() (beforeunload/pagehide) reaches the socket only
    // through wsManager.disconnect() -> _cleanup().
    wsManager.disconnect();

    expect(ws.closeHistory).toEqual([{ code: 1000, reason: 'page unload' }]);
    const lines = consoleLines();
    expect(lines).toContain('[WsManager] closing: reason=page unload');
    const disconnected = lines.find((l) => l.includes('Disconnected'));
    expect(disconnected).toContain('reason=(none)');
    expect(disconnected).toContain('wasClean=true');
  });

  it('does not log closing when a reconnect replaces a socket already closed by a drop', () => {
    wsManager.connect();
    const first = FakeWebSocket.instances[0];
    first.simulateOpen();
    first.drop(1006);

    // Reconnect after backoff: the old socket is already CLOSED, so its
    // close() is a no-op and must not print a closing: line that has no
    // matching Disconnected line.
    vi.advanceTimersByTime(3000); // RECONNECT_DELAYS[0]
    expect(FakeWebSocket.instances.length).toBe(2);
    const lines = consoleLines();
    expect(lines.some((l) => l.includes('closing:'))).toBe(false);
    expect(lines.some((l) => l.includes('Disconnected'))).toBe(true);
  });

  it('does not log closing when disconnect() meets a socket already closed by a drop', () => {
    wsManager.connect();
    const ws = FakeWebSocket.instances[0];
    ws.simulateOpen();
    ws.drop(1006);

    wsManager.disconnect();

    expect(consoleLines().some((l) => l.includes('closing:'))).toBe(false);
  });

  it('uses a distinct reason marker for each ws.close() call site', () => {
    const observed: string[] = [];

    // Site 1: _doConnect replaces the previous socket.
    wsManager.connect();
    const first = FakeWebSocket.instances[0];
    first.simulateOpen();
    wsManager.connect();
    observed.push(first.closeHistory[0].reason);

    // Site 3: disconnect() tears the current socket down.
    const second = FakeWebSocket.instances[1];
    second.simulateOpen();
    wsManager.disconnect();
    observed.push(second.closeHistory[0].reason);

    // Site 2: the heartbeat closes a connection whose probe went unanswered.
    wsManager.connect(); // re-enable after disconnect()
    const third = FakeWebSocket.instances[2];
    third.simulateOpen();
    third.simulateMessage({ channel: 'notify', event: 'heartbeat.seed', data: {} });
    vi.advanceTimersByTime(4 * TICK); // 3 cadence/probe ticks + 1 unanswered
    observed.push(third.closeHistory[0].reason);

    expect(observed).toEqual([
      'replacing socket during connect',
      'page unload',
      'heartbeat probe unanswered',
    ]);
    expect(new Set(observed).size).toBe(3);
  });
});
