/**
 * WebSocket event manager for unified streaming.
 *
 * Replaces SSE connections (notify + replay) with a single WebSocket.
 * Auto-reconnects with exponential backoff.
 */

type NotifyHandler = (event: string, data: any) => void;
type ReplayHandler = (sessionId: string, event: string, data: any) => void;

interface WsMessage {
  channel?: string;
  type?: string;
  event?: string;
  session_id?: string;
  data?: any;
}

const WS_URL = `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/ws/events`;
const RECONNECT_DELAYS = [3000, 6000, 12000, 30000]; // Exponential backoff
const MAX_RECONNECT_ATTEMPTS = 10;
const HEARTBEAT_INTERVAL = 30000; // 30s
const MESSAGE_MAX_SIZE = 65536; // 64KB

// One close-reason marker per ws.close() call site. The marker travels in
// the close-frame reason so the peer can identify which site closed the
// connection (this backend does not read it yet, but a future one can).
// Our own onclose never echoes it back: event.reason carries the reason
// RECEIVED from the peer, and this backend always replies with an empty
// one, so the local Disconnected line shows reason=(none) for every
// locally initiated close. The call site is named instead by the
// `[WsManager] closing:` line logged right before each close(). Keep
// markers distinct; browsers cap close reasons at 123 bytes.
const CLOSE_REASON_REPLACE = 'replacing socket during connect';
const CLOSE_REASON_HEARTBEAT = 'heartbeat probe unanswered';
const CLOSE_REASON_PAGE_UNLOAD = 'page unload';

class WsManager {
  private ws: WebSocket | null = null;
  private reconnectAttempts = 0;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private heartbeatTimer: ReturnType<typeof setInterval> | null = null;
  // Timestamp of the last inbound message (any frame, pong included).
  // Seeded on every connection open so the staleness check never runs
  // against the epoch value 0.
  private lastMessageTime = 0;
  // True after a staleness probe ping went out and before any inbound
  // message answered it. The connection is only closed once a probe has
  // gone unanswered for a full heartbeat interval.
  private probePending = false;

  // Subscriptions
  private notifyListeners: Set<NotifyHandler> = new Set();
  private replayListeners: Map<string, Set<ReplayHandler>> = new Map();
  private subscriptions: Set<string> = new Set(); // Active replay session IDs

  // State
  private _connected = false;
  private _enabled = false;

  get connected(): boolean {
    return this._connected;
  }

  /**
   * Check if WebSocket is supported in this browser.
   */
  static isSupported(): boolean {
    return typeof WebSocket !== 'undefined' && WebSocket.CLOSING === 2;
  }

  /**
   * Instance method wrapper for static isSupported().
   * Convenience for checking support on the singleton instance.
   */
  checkSupported(): boolean {
    return WsManager.isSupported();
  }

  /**
   * Ensure the WebSocket is connected. If disconnected and enabled,
   * reset reconnect attempts and connect immediately.
   * Safe to call multiple times — no-op if already connected.
   */
  ensureConnected(): void {
    if (!this._connected && this._enabled) {
      console.log('[WsManager] ensureConnected: reconnecting');
      this.reconnectAttempts = 0;
      this._doConnect();
    }
  }

  /**
   * Enable and connect the WebSocket.
   */
  connect(): void {
    if (!WsManager.isSupported()) {
      console.warn('[WsManager] WebSocket not supported, falling back to SSE');
      return;
    }

    this._enabled = true;
    this._doConnect();
  }

  /**
   * Disable and disconnect the WebSocket.
   */
  disconnect(): void {
    this._enabled = false;
    this._cleanup();
  }

  /**
   * Subscribe to global notify events.
   * Returns an unsubscribe function.
   */
  addNotifyListener(fn: NotifyHandler): () => void {
    this.notifyListeners.add(fn);
    return () => this.notifyListeners.delete(fn);
  }

  /**
   * Subscribe to replay events for a specific session.
   * Returns an unsubscribe function.
   */
  addReplayListener(sessionId: string, fn: ReplayHandler): () => void {
    if (!this.replayListeners.has(sessionId)) {
      this.replayListeners.set(sessionId, new Set());
    }
    this.replayListeners.get(sessionId)!.add(fn);
    return () => {
      const listeners = this.replayListeners.get(sessionId);
      if (listeners) {
        listeners.delete(fn);
        if (listeners.size === 0) {
          this.replayListeners.delete(sessionId);
        }
      }
    };
  }

  /**
   * Subscribe to replay events for a session.
   * Sends subscribe_replay message to server.
   */
  subscribeReplay(sessionId: string): void {
    if (this.subscriptions.has(sessionId)) {
      return; // Already subscribed
    }
    this.subscriptions.add(sessionId);
    this._send({
      type: 'subscribe_replay',
      session_id: sessionId,
    });
  }

  /**
   * Unsubscribe from replay events for a session.
   * Sends unsubscribe_replay message to server.
   */
  unsubscribeReplay(sessionId: string): void {
    if (!this.subscriptions.has(sessionId)) {
      return;
    }
    this.subscriptions.delete(sessionId);
    this._send({
      type: 'unsubscribe_replay',
      session_id: sessionId,
    });
  }

  /**
   * Drop a session's subscription when its stream ends (done/no_stream/apperror/error/cancel).
   * Delegates to unsubscribeReplay(), so a tracked session now gets a real
   * unsubscribe_replay frame that releases the server-side replay slot
   * immediately instead of waiting for the backend _drain_queue sentinel.
   * The two paths are redundant by design and idempotent on both sides:
   * the backend's `in replay_subs` guard makes a late frame a no-op.
   * Sessions not tracked locally return early without sending a frame.
   */
  clearSubscription(sessionId: string): void {
    this.unsubscribeReplay(sessionId);
  }

  /**
   * Connect to a session's replay stream (subscribe + listen).
   * Returns an unsubscribe function.
   */
  connectSession(sessionId: string, handler: ReplayHandler): () => void {
    const unsub = this.addReplayListener(sessionId, handler);
    this.subscribeReplay(sessionId);
    return () => {
      unsub();
      // Note: We don't auto-unsubscribe replay because other listeners may exist
    };
  }

  /**
   * Disconnect from a session's replay stream (unsubscribe + remove listeners).
   */
  disconnectSession(sessionId: string): void {
    this.replayListeners.delete(sessionId);
    this.unsubscribeReplay(sessionId);
  }

  // ── Private methods ──────────────────────────────────────────────────────

  private _doConnect(): void {
    if (this.ws) {
      // Diagnostic: names this close() site. Logged only while the socket
      // can still close — close() on a CLOSED socket is a no-op, and an
      // unconditional log would print a "closing" line with no matching
      // Disconnected line (e.g. an abnormal drop left this socket behind).
      if (this.ws.readyState !== WebSocket.CLOSED) {
        console.log(`[WsManager] closing: reason=${CLOSE_REASON_REPLACE}`);
      }
      this.ws.close(1000, CLOSE_REASON_REPLACE);
    }

    try {
      this.ws = new WebSocket(WS_URL);
    } catch (e) {
      console.error('[WsManager] Failed to create WebSocket:', e);
      this._scheduleReconnect();
      return;
    }

    this.ws.onopen = () => {
      console.log('[WsManager] Connected');
      this._connected = true;
      this.reconnectAttempts = 0;
      // Start the staleness clock at connect time: a connection that has
      // not received anything yet is not stale until HEARTBEAT_INTERVAL * 2
      // has elapsed since it opened.
      this.lastMessageTime = Date.now();
      this.probePending = false;
      this._startHeartbeat();
      this._resubscribeAll();
    };

    this.ws.onmessage = (event) => {
      this.lastMessageTime = Date.now();
      // Any inbound frame (pong or data) proves the connection is alive,
      // so it also answers any outstanding staleness probe.
      this.probePending = false;
      this._handleMessage(event.data);
    };

    this.ws.onclose = (event) => {
      // code + reason + wasClean together distinguish a clean close
      // (code 1000, wasClean true) from an abnormal network drop
      // (code 1006, wasClean false). `reason` is the reason RECEIVED from
      // the peer — never the reason this client sent — so locally
      // initiated closes log reason=(none) against this backend. Pair
      // this line with the `closing:` line logged right before each
      // close() to tell which call site closed the socket.
      console.log(
        `[WsManager] Disconnected: code=${event.code} reason=${event.reason || '(none)'} wasClean=${event.wasClean}`
      );
      this._connected = false;
      this._stopHeartbeat();

      if (this._enabled && event.code !== 1000) {
        this._scheduleReconnect();
      }
    };

    this.ws.onerror = (event) => {
      console.error('[WsManager] Error:', event);
    };
  }

  private _handleMessage(data: string): void {
    try {
      const msg: WsMessage = JSON.parse(data);

      // Handle pong response
      if (msg.type === 'pong') {
        return;
      }

      // Route by channel
      if (msg.channel === 'notify') {
        this._dispatchNotify(msg.event!, msg.data);
      } else if (msg.channel === 'replay') {
        this._dispatchReplay(msg.session_id!, msg.event!, msg.data);
      }
    } catch (e) {
      console.error('[WsManager] Failed to parse message:', e);
    }
  }

  private _dispatchNotify(event: string, data: any): void {
    for (const fn of this.notifyListeners) {
      try {
        fn(event, data);
      } catch (e) {
        console.error('[WsManager] Notify listener error:', e);
      }
    }
  }

  private _dispatchReplay(sessionId: string, event: string, data: any): void {
    const listeners = this.replayListeners.get(sessionId);
    if (listeners) {
      for (const fn of listeners) {
        try {
          fn(sessionId, event, data);
        } catch (e) {
          console.error('[WsManager] Replay listener error:', e);
        }
      }
    }
  }

  private _send(msg: object): boolean {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      return false;
    }
    const json = JSON.stringify(msg);
    if (json.length > MESSAGE_MAX_SIZE) {
      console.error('[WsManager] Message too large:', json.length);
      return false;
    }
    this.ws.send(json);
    return true;
  }

  private _resubscribeAll(): void {
    // Resubscribe all active replay sessions
    for (const sessionId of this.subscriptions) {
      this._send({
        type: 'subscribe_replay',
        session_id: sessionId,
      });
    }
  }

  private _scheduleReconnect(): void {
    if (this.reconnectAttempts >= MAX_RECONNECT_ATTEMPTS) {
      console.error('[WsManager] Max reconnect attempts reached');
      return;
    }

    const delay = RECONNECT_DELAYS[
      Math.min(this.reconnectAttempts, RECONNECT_DELAYS.length - 1)
    ];
    this.reconnectAttempts++;

    console.log(`[WsManager] Reconnecting in ${delay}ms (attempt ${this.reconnectAttempts})`);
    this.reconnectTimer = setTimeout(() => this._doConnect(), delay);
  }

  private _startHeartbeat(): void {
    this._stopHeartbeat();
    this.heartbeatTimer = setInterval(() => {
      const now = Date.now();
      if (now - this.lastMessageTime > HEARTBEAT_INTERVAL * 2) {
        if (!this.probePending) {
          // First sign of staleness: probe with a ping before tearing the
          // connection down. The backend answers with pong; any inbound
          // message clears the probe via onmessage.
          this.probePending = true;
          console.warn('[WsManager] No messages received, probing with ping');
          this._send({ type: 'ping' });
          return;
        }
        // A probe went out on a previous tick and nothing came back: the
        // connection is stale. Close it so reconnect + resubscribe run.
        console.warn('[WsManager] Heartbeat probe unanswered, closing stale connection');
        // Same guard as _doConnect: a CLOSED socket makes close() a
        // no-op, so skip the closing: line rather than log a phantom.
        if (this.ws && this.ws.readyState !== WebSocket.CLOSED) {
          console.log(`[WsManager] closing: reason=${CLOSE_REASON_HEARTBEAT}`);
        }
        this.ws?.close(1000, CLOSE_REASON_HEARTBEAT);
        return;
      }
      // Healthy: keep the regular ping cadence.
      this._send({ type: 'ping' });
    }, HEARTBEAT_INTERVAL);
  }

  private _stopHeartbeat(): void {
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }
  }

  private _cleanup(): void {
    this._stopHeartbeat();
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.ws) {
      // Diagnostic: production reaches this teardown only through
      // closeAllStreams() on page unload (beforeunload/pagehide).
      // Skip the log when the socket is already CLOSED (left behind by a
      // drop): close() would be a no-op with no matching Disconnected.
      if (this.ws.readyState !== WebSocket.CLOSED) {
        console.log(`[WsManager] closing: reason=${CLOSE_REASON_PAGE_UNLOAD}`);
      }
      this.ws.close(1000, CLOSE_REASON_PAGE_UNLOAD);
      this.ws = null;
    }
    this._connected = false;
  }
}

// Singleton instance
export const wsManager = new WsManager();

// Export types for consumers
export type { NotifyHandler, ReplayHandler };
