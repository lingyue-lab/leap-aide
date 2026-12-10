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
  onopen: ((ev: unknown) => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onclose: ((ev: { code: number; reason: string }) => void) | null = null;
  onerror: ((ev: unknown) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send(data: string): void {
    this.sent.push({ at: Date.now(), msg: JSON.parse(data) });
  }

  // Mirrors the browser: client close() completes the handshake with
  // code 1000 and is a no-op on an already-closed socket.
  close(): void {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    this.closeCalls += 1;
    this.onclose?.({ code: 1000, reason: '' });
  }

  /** Server-initiated / abnormal drop (e.g. half-open TCP). */
  drop(code = 1006): void {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.({ code, reason: '' });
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
