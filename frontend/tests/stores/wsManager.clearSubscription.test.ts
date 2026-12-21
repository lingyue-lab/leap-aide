/**
 * clearSubscription behaviour of the wsManager singleton.
 *
 * Pins issue #168: clearSubscription used to only drop the local
 * subscription entry, so when a stream ended (done/no_stream/error)
 * the frontend stopped tracking the session but the backend kept the
 * replay slot until its own drain-queue sentinel reclaimed it. The
 * method must now delegate to unsubscribeReplay() and actually send
 * an unsubscribe_replay frame, while staying a no-op for sessions
 * that are not tracked locally.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

type WsManagerModule = typeof import('@/stores/wsManager');
let wsManager: WsManagerModule['wsManager'];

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
  onclose: ((ev: { code: number; reason: string; wasClean: boolean }) => void) | null = null;
  onerror: ((ev: unknown) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send(data: string): void {
    this.sent.push({ at: Date.now(), msg: JSON.parse(data) });
  }

  // Mirrors the browser: a local close() completes the handshake, is a
  // no-op on an already-closed socket, and reports wasClean true with an
  // empty peer reason (this backend never echoes the close reason).
  close(code = 1000, reason = ''): void {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    this.closeCalls += 1;
    this.onclose?.({ code, reason: '', wasClean: true });
  }

  simulateOpen(): void {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.({});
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
  // Connect and open first so _send sees an OPEN socket: it compares
  // readyState against the global WebSocket.OPEN read at send time.
  wsManager.connect();
  FakeWebSocket.instances[0].simulateOpen();
});

afterEach(() => {
  wsManager.disconnect(); // stop heartbeat/reconnect timers on the fake clock
  vi.useRealTimers();
  vi.restoreAllMocks();
  (globalThis as any).WebSocket = originalWebSocket;
});

describe('wsManager clearSubscription — unsubscribe_replay delegation', () => {
  it('clearSubscription sends unsubscribe_replay for a subscribed session', () => {
    wsManager.subscribeReplay('s1');
    const ws = FakeWebSocket.instances[0];
    const before = ws.sent.length;
    wsManager.clearSubscription('s1');
    const sent = ws.sent.slice(before).map((s) => s.msg);
    expect(sent).toContainEqual({ type: 'unsubscribe_replay', session_id: 's1' });
    // local tracking was cleared too: the next subscribe sends a fresh frame
    wsManager.subscribeReplay('s1');
    expect(ws.sent[ws.sent.length - 1].msg)
      .toEqual({ type: 'subscribe_replay', session_id: 's1' });
  });

  it('clearSubscription sends nothing for an untracked session', () => {
    const ws = FakeWebSocket.instances[0];
    const before = ws.sent.length;
    wsManager.clearSubscription('ghost');
    expect(ws.sent.length).toBe(before);
  });
});
