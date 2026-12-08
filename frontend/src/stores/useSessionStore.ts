import { create } from 'zustand';
import type { Session, SessionListItem } from '@/types';
import { useChatStore } from '@/stores/useChatStore';
import { useWorkspaceStore } from '@/stores/useWorkspaceStore';

interface SessionState {
  sessions: SessionListItem[];
  currentSessionId: string | null;
  currentSession: Session | null;
  loading: boolean;
  error: string | null;
  gatewayOnline: boolean;
  /** DB rowid of the search-hit message to scroll to after session loads */
  matchMessageId: number | null;
  /** Bumped on every delegate_children_changed SSE event so the sidebar can
   *  refresh its cached delegate-children list (dropping stale child IDs). */
  delegateChildrenVersion: number;
  /** Placeholder Session shown when the user clicked `+` but hasn't sent the
   *  first message yet. Lives only in the frontend store — no backend call
   *  happens until the user actually sends a message, at which point the
   *  backend creates the real session and `promotePendingToReal` swaps it in.
   *  Drives the welcome-state rendering branch in MainContent. */
  pendingNewSession: Session | null;
  /** B.6 — true while the welcome-state placeholder is being promoted to a
   *  real session (POST /api/chat/start round-trip + StreamManager reconnect).
   *  Drives the Loading Spinner in WelcomeState. */
  pendingNewSessionPromoting: boolean;

  // Actions
  loadSessions: () => Promise<void>;
  createSession: (workspace?: string) => Promise<Session>;
  selectSession: (id: string | null, matchMessageId?: number | null) => void;
  loadSession: (id: string) => Promise<boolean>;
  renameSession: (id: string, title: string) => Promise<void>;
  deleteSession: (id: string) => Promise<void>;
  pinSession: (id: string, pinned: boolean) => Promise<void>;
  clearSession: (id: string) => Promise<void>;
  updateCurrentSession: (session: Partial<Session>) => void;
  /** Update only the title in the sidebar session list (for live title push from StreamManager) */
  updateSessionListTitle: (sessionId: string, title: string) => void;
  /** Update last_seen_msg_count in the sidebar session list (optimistic update after markSeen) */
  updateSessionLastSeen: (sessionId: string, count: number) => void;
  /** Assign (or switch) the workspace path for a session */
  assignWorkspace: (id: string, workspace: string) => Promise<void>;
  /** Update the skill binding list for a session */
  updateSessionSkills: (id: string, skills: string[] | null) => Promise<void>;
  /** Update the model for a specific session */
  updateSessionModel: (id: string, model: string) => Promise<void>;
  /** Update the reasoning effort for a specific session */
  updateSessionReasoningEffort: (id: string, effort: string | null) => Promise<void>;
  /** Update the personality for a specific session */
  updateSessionPersonality: (id: string, personality: string | null) => Promise<void>;
  /** Bump delegateChildrenVersion to trigger sidebar refresh of delegate children cache */
  bumpDelegateChildrenVersion: () => void;
  /** Enter welcome state: build a local placeholder Session, set as active,
   *  but do NOT touch `sessions[]` (sidebar stays empty of this row). */
  enterPendingNewSession: (workspace?: string) => void;
  /** Exit welcome state without replacing currentSession — used when canceling
   *  or when an external navigation clears the placeholder. */
  exitPendingNewSession: () => void;
  /** Welcome → active swap: backend has materialized the real session; insert
   *  it at the top of `sessions[]`, replace the placeholder currentSession,
   *  clear pendingNewSession. Mirrors currentSession per CLAUDE.md rule #8. */
  promotePendingToReal: (realSession: Session) => void;
  /** B.6 — flip the promoting flag; WelcomeState spinner shows while true. */
  setPendingNewSessionPromoting: (v: boolean) => void;
}

// Issue #16: loadSessions() is async now (was a synchronous XHR that froze
// the main thread).  Overlapping loads are ordered by this sequence number —
// every call takes the next `_loadSeq`, and only the call whose seq still
// matches when the response lands may apply it.
let _loadSeq = 0;

/**
 * Build an optimistic Session stub from a sidebar list row so selectSession
 * can update the topbar/composer in the same tick as the click.
 *
 * Only identity + display fields are copied; `messages`/`tool_calls` stay
 * empty because the real payload arrives via loadSession() — consumers that
 * render messages read from useChatStore (cache/StreamManager), not from
 * currentSession.messages.  Fields the list endpoint doesn't carry (e.g.
 * pending_user_message) stay undefined until the full load lands.
 */
function buildSessionStub(item: SessionListItem | undefined): Session | null {
  if (!item) return null;
  return {
    session_id: item.session_id,
    title: item.title,
    workspace: item.workspace,
    model: item.model ?? '',
    model_invalid: item.model_invalid,
    reasoning_effort: item.reasoning_effort ?? null,
    personality: item.personality ?? null,
    service_tier: item.service_tier ?? null,
    pinned: item.pinned ?? false,
    skills: item.skills ?? null,
    message_count: item.message_count,
    last_seen_msg_count: item.last_seen_msg_count ?? null,
    created_at: item.created_at,
    updated_at: item.updated_at,
    input_tokens: item.input_tokens,
    output_tokens: item.output_tokens,
    estimated_cost: item.estimated_cost ?? null,
    context_length: item.context_length,
    last_prompt_tokens: item.last_prompt_tokens,
    threshold_tokens: item.threshold_tokens,
    last_compression_time: item.last_compression_time,
    is_subagent_session: item.is_subagent_session,
    _parent_session_id: item._parent_session_id ?? null,
    _readonly: item._readonly,
    active_stream_id: item.active_stream_id ?? null,
    messages: [],
  } as Session;
}

export const useSessionStore = create<SessionState>((set, get) => ({
  sessions: [],
  currentSessionId: null,
  currentSession: null,
  loading: false,
  error: null,
  gatewayOnline: false,
  matchMessageId: null,
  delegateChildrenVersion: 0,
  pendingNewSession: null,
  pendingNewSessionPromoting: false,

  loadSessions: async () => {
    // Issue #16: async fetch (was a synchronous XHR that froze the main
    // thread for its whole duration — the "page dead while switching
    // panels" bug).  Ordering vs. concurrent loads is kept by a monotonic
    // sequence number: only the newest request may apply its response.
    // Ordering vs. notify events (begin_stream / upsert_session) is kept by
    // notifyManager's baseline buffer — see handleNotifyEvent.
    const seq = ++_loadSeq;
    set({ loading: true, error: null });
    try {
      const res = await fetch('/api/sessions', { credentials: 'include' });
      if (!res.ok) throw new Error('Failed to load sessions');
      const data = await res.json();
      if (seq !== _loadSeq) return; // superseded by a newer loadSessions()
      const sessions: SessionListItem[] = data.sessions || [];
      // After loading sessions from DB, ensure the active session's title
      // stays in sync between sidebar (sessions[]) and topbar (currentSession).
      const activeId = useSessionStore.getState().currentSessionId;
      const activeSession = useSessionStore.getState().currentSession;
      if (activeId && activeSession?.title) {
        for (const s of sessions) {
          if (s.session_id === activeId) {
            s.title = activeSession.title;
            break;
          }
        }
      }
      set({ sessions, loading: false });
    } catch (err) {
      if (seq !== _loadSeq) return;
      set({ error: (err as Error).message, loading: false });
    }
  },

  createSession: async (workspace?: string) => {
    // Legacy entry point kept for backward compat (SessionList.handleNewChat
    // already awaits this).  The new flow goes through enterPendingNewSession
    // directly — no backend call until the user sends the first message.
    get().enterPendingNewSession(workspace);
    // Return a synthetic placeholder so callers awaiting the original Session
    // shape don't NPE.  It is replaced by the real session via
    // promotePendingToReal on first send.
    return get().currentSession as Session;
  },

  enterPendingNewSession: (workspace?: string) => {
    const state = get();
    // no-op: user already in welcome state (matches the no-op-on-+-again decision).
    if (state.pendingNewSession) return;

    // Placeholder sid is just a local handle — backend will mint its own real
    // session_id on first send (see api/routes.py:_handle_chat_start auto-create
    // branch).  Format is arbitrary; the `new-local-` prefix only helps log triage.
    const placeholderSid = `new-local-${crypto.randomUUID()}`;
    // A new conversation starts from the configured default, never by
    // inheriting the previous session's model — display and the first sent
    // message must agree (issue #44).  settings.model is a CLI-shaped config
    // value (bare or namespaced), so it is not used here either; an empty
    // placeholder lets the composer resolve the live configured default's
    // catalog identity itself (issue #55).
    const placeholderModel = '';
    // New sessions default to the built-in Default workspace — no
    // inheritance from the current session (workspace ownership lives on
    // state.db cwd; the WebUI's only default is builtin Default, issue #7).
    // Falls back to undefined → backend new_session() resolves Default.
    const builtinDefaultWs = useWorkspaceStore.getState().workspaces
      .find((w) => w.builtin)?.path;
    const placeholder: Session = {
      session_id: placeholderSid,
      title: 'Untitled',
      workspace: workspace || builtinDefaultWs || undefined,
      model: placeholderModel,
      reasoning_effort: null,
      personality: null,
      pinned: false,
      messages: [],
      created_at: Date.now() / 1000,
    } as Session;

    set({
      currentSessionId: placeholderSid,
      currentSession: placeholder,
      pendingNewSession: placeholder,
    });
    // ── Reset chatStore so the compose footer shows defaults in welcome state ──
    // enterPendingNewSession is the single entry point for entering welcome
    // state (called from both sidebar '+' and WelcomeState's mount effect).
    // The no-op guard above ensures we only reset on a real transition.
    // StreamManager's _sessionStates and _sessionCache are untouched, so any
    // in-flight stream on the previous session and any cached session data
    // survive and can be restored when the user navigates back.
    useChatStore.getState().reset();
    // Note: sessions[] intentionally NOT touched (per requirement "sidebar不动").
  },

  exitPendingNewSession: () => {
    set({ pendingNewSession: null, pendingNewSessionPromoting: false });
  },

  promotePendingToReal: (realSession: Session) => {
    set((state) => {
      const item: SessionListItem = {
        session_id: realSession.session_id,
        title: realSession.title,
        created_at: realSession.created_at,
        pinned: realSession.pinned ?? false,
        workspace: realSession.workspace,
        // Carry active_stream_id from the POST /api/chat/start response
        // (api/routes.py:4213). The backend fires `begin_stream` notify
        // synchronously before the HTTP response, so the notify handler in
        // notifyManager.ts arrives BEFORE this promotion runs and finds no
        // session to update in `sessions[]` (placeholder hasn't promoted
        // yet) — leaving active_stream_id undefined on the sidebar row.
        // Without it, the breathing pulse only shows while the new session
        // is the active one (chatStore.activeStreamId set); selecting any
        // other session hides it for the rest of the stream. Copying the
        // field here restores the intended behavior: pulse shows whenever
        // the session is streaming, regardless of selection.
        active_stream_id: realSession.active_stream_id ?? undefined,
      };
      // Dedupe: same as createSession path — the WebSocket upsert_session
      // event for the freshly-created session may have already pre-inserted
      // a placeholder before our HTTP response arrived.
      const exists = state.sessions.some((s) => s.session_id === realSession.session_id);
      return {
        sessions: exists
          ? state.sessions.map((s) => (s.session_id === realSession.session_id ? { ...s, ...item } : s))
          : [item, ...state.sessions],
        pendingNewSession: null,
        pendingNewSessionPromoting: false,
        currentSessionId: realSession.session_id,
        currentSession: realSession,
      };
    });
  },

  setPendingNewSessionPromoting: (v: boolean) => {
    set({ pendingNewSessionPromoting: v });
  },

  selectSession: (id, matchMessageId = null) => {
    // If we're in welcome state (placeholder Session with no real session yet)
    // and the user clicks a sidebar session, exit welcome so the chat view
    // actually switches.  Without this guard, NonTerminalContent short-circuits
    // on pendingNewSession and the chat view never updates — looks like the
    // click had no response.
    set((state) => {
      // Optimistic currentSession: materialize a Session stub from the
      // already-loaded sidebar row so the topbar title, composer gating
      // (is_subagent_session / _readonly) and model/workspace chips flip in
      // the same tick as the click — without waiting for the
      // GET /api/session round-trip (which can take seconds on large
      // sessions and used to leave the topbar stale until
      // refreshFromBackend).  loadSession() replaces the stub with the full
      // payload when it lands; its stale-guard keeps the last write.
      const stub = id ? buildSessionStub(state.sessions.find((s) => s.session_id === id)) : null;
      const base = {
        currentSessionId: id,
        matchMessageId,
        // Only overwrite currentSession when actually switching sessions —
        // re-selecting the current one (e.g. clearing a search match) must
        // not downgrade the fully-loaded session back to a message-less stub.
        ...(stub && state.currentSession?.session_id !== id ? { currentSession: stub } : {}),
      };
      if (state.pendingNewSession) {
        return {
          ...base,
          pendingNewSession: null,
          // When no stub is available (unknown id), currentSession stays the
          // placeholder — ChatInterface's session switch useEffect will call
          // loadSession(id) which replaces it via the stale-guard.
        };
      }
      return base;
    });
  },

  loadSession: async (id) => {
    // A full read is the only path that gives the message area its history.
    // Two attempts absorb a transient network/parse failure. Returning false
    // (instead of resolving silently after swallowing the error) lets the
    // session-switch path retry and report the failure; previously it ran the
    // refresh against the optimistic stub from selectSession (messages: []),
    // which left the chat permanently blank with no spinner and no error.
    let lastError: Error | null = null;
    for (let attempt = 1; attempt <= 2; attempt++) {
      set({ loading: true, error: null });
      try {
        const response = await fetch(`/api/session?session_id=${encodeURIComponent(id)}`, {
          credentials: 'include',
        });
        if (!response.ok) throw new Error('Failed to load session');
        const { session } = await response.json();
        if (!session || typeof session !== 'object') {
          throw new Error('Malformed session payload');
        }
        // A full read must carry the history it declares. A degraded read
        // (e.g., a state.db failure) can return an empty list with a non-zero
        // message_count; treating that as success left the chat blank because
        // nothing else retried.
        const declared = Number((session as { message_count?: unknown }).message_count);
        const messages = (session as { messages?: unknown }).messages;
        const loaded = Array.isArray(messages) ? messages.length : 0;
        if (Number.isFinite(declared) && declared > 0 && loaded === 0) {
          throw new Error('Session payload is missing its message history');
        }
        // Only update currentSessionId if it still matches what we loaded.
        // This prevents a race where the user switched away while the request
        // was in-flight, and the late response would snap back to the old session.
        set((state) => ({
          // Guard currentSession the same way as currentSessionId: a late response
          // for a session the user already navigated away from must not overwrite
          // the currently-displayed session (this was the root cause of stale
          // messages/date-separators leaking across sessions on rapid switching).
          currentSession: state.currentSessionId === id ? session : state.currentSession,
          currentSessionId: state.currentSessionId === id ? id : state.currentSessionId,
          loading: false,
        }));
        // Sync the loaded title into the sidebar list so the sidebar and
        // topbar never diverge (especially after async LLM title generation).
        if (session?.title) {
          set((state) => ({
            sessions: state.sessions.map((s) =>
              s.session_id === id ? { ...s, title: session.title } : s
            ),
          }));
        }
        return true;
      } catch (err) {
        lastError = err as Error;
        if (attempt < 2) {
          await new Promise((resolve) => setTimeout(resolve, 300));
        }
      }
    }
    set({ error: lastError?.message ?? 'Failed to load session', loading: false });
    return false;
  },

  renameSession: async (id, title) => {
    try {
      await fetch('/api/session/rename', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: id, title }),
        credentials: 'include',
      });
      set((state) => ({
        sessions: state.sessions.map((s) =>
          s.session_id === id ? { ...s, title } : s
        ),
        currentSession: state.currentSession?.session_id === id
          ? { ...state.currentSession, title }
          : state.currentSession,
      }));
    } catch (err) {
      throw err;
    }
  },

  deleteSession: async (id) => {
    try {
      await fetch('/api/session/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: id }),
        credentials: 'include',
      });
      set((state) => {
        const sessions = state.sessions.filter((s) => s.session_id !== id);
        const currentSessionId = state.currentSessionId === id ? null : state.currentSessionId;
        return {
          sessions,
          currentSessionId,
          currentSession: currentSessionId === null ? null : state.currentSession,
        };
      });
    } catch (err) {
      throw err;
    }
  },

  pinSession: async (id, pinned) => {
    // Pin is list-top metadata only since issue #37 — the shared browser
    // desktop boots at server start, so there is no long-running pin
    // round-trip to track with a store flag.
    await fetch('/api/session/pin', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: id, pinned }),
      credentials: 'include',
    });
    // Pin/unpin only flips the pinned flag server-side — the session's
    // skills list is never mutated, so local state just mirrors `pinned`.
    set((state) => ({
      sessions: state.sessions.map((s) =>
        s.session_id === id ? { ...s, pinned } : s
      ),
      // Mirror pinned into currentSession so consumers reading
      // currentSession.pinned re-render immediately, without requiring
      // a session switch round-trip.
      currentSession:
        state.currentSession?.session_id === id
          ? { ...state.currentSession, pinned }
          : state.currentSession,
    }));
  },

  clearSession: async (id) => {
    try {
      await fetch('/api/session/clear', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: id }),
        credentials: 'include',
      });
      set((state) => ({
        currentSession: state.currentSession?.session_id === id
          ? { ...state.currentSession, messages: [] }
          : state.currentSession,
      }));
    } catch (err) {
      throw err;
    }
  },

  updateCurrentSession: (updates) => {
    set((state) => ({
      currentSession: state.currentSession
        ? { ...state.currentSession, ...updates }
        : null,
    }));
  },

  updateSessionListTitle: (sessionId: string, title: string) => {
    set((state) => ({
      sessions: state.sessions.map((s) =>
        s.session_id === sessionId ? { ...s, title } : s
      ),
      // Mirror title into currentSession so topbar (which reads
      // currentSession.title directly) reflects streaming-generated titles
      // without requiring a session switch round-trip.
      currentSession:
        state.currentSession?.session_id === sessionId
          ? { ...state.currentSession, title }
          : state.currentSession,
    }));
  },

  updateSessionLastSeen: (sessionId: string, count: number) => {
    set((state) => ({
      sessions: state.sessions.map((s) =>
        s.session_id === sessionId ? { ...s, last_seen_msg_count: count } : s
      ),
    }));
  },

  assignWorkspace: async (id, workspace) => {
    // Welcome-state placeholder: this session exists only on the client — the
    // backend mints the real id on the first /api/chat/start. POSTing here
    // would 404 ("Session not found") and leave the chip stuck on its previous
    // value. Keep the pick in the local placeholder instead; WelcomeState
    // forwards currentSession.workspace as body.workspace on the first send,
    // so the real session is created with it (issue #4).
    const pending = get().pendingNewSession;
    if (pending && pending.session_id === id) {
      set((state) => ({
        currentSession:
          state.currentSession?.session_id === id
            ? { ...state.currentSession, workspace }
            : state.currentSession,
        pendingNewSession: { ...pending, workspace },
      }));
      return;
    }
    const response = await fetch('/api/session/workspace', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: id, workspace }),
      credentials: 'include',
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error((data as { error?: string }).error || 'Failed to assign workspace');
    }
    set((state) => ({
      sessions: state.sessions.map((s) =>
        s.session_id === id ? { ...s, workspace } : s
      ),
      currentSession:
        state.currentSession?.session_id === id
          ? { ...state.currentSession, workspace }
          : state.currentSession,
    }));
  },

  updateSessionSkills: async (id, skills) => {
    const response = await fetch('/api/session/skills', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: id, skills: skills ?? [] }),
      credentials: 'include',
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error((data as { error?: string }).error || 'Failed to update session skills');
    }
    set((state) => ({
      sessions: state.sessions.map((s) =>
        s.session_id === id ? { ...s, skills } : s
      ),
      currentSession:
        state.currentSession?.session_id === id
          ? { ...state.currentSession, skills }
          : state.currentSession,
    }));
  },

  updateSessionModel: async (id, model) => {
    const response = await fetch('/api/session/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: id, model }),
      credentials: 'include',
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error((data as { error?: string }).error || 'Failed to update session model');
    }
    // Trust the server's normalized identity: a picker id the backend cannot
    // route (bare id outside the catalog) comes back with model_invalid=true,
    // so the composer must keep the error text and send gating (issue #55).
    const data = await response.json().catch(() => ({}));
    const updated = (data as { session?: Partial<Session> }).session;
    set((state) => ({
      currentSession:
        state.currentSession?.session_id === id
          ? {
              ...state.currentSession,
              model: typeof updated?.model === 'string' ? updated.model : model,
              model_invalid: Boolean(updated?.model_invalid),
            }
          : state.currentSession,
    }));
  },

  updateSessionReasoningEffort: async (id, effort) => {
    const response = await fetch('/api/session/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: id, reasoning_effort: effort }),
      credentials: 'include',
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error((data as { error?: string }).error || 'Failed to update reasoning effort');
    }
    set((state) => ({
      currentSession:
        state.currentSession?.session_id === id
          ? { ...state.currentSession, reasoning_effort: effort }
          : state.currentSession,
    }));
  },

  updateSessionPersonality: async (id, personality) => {
    const response = await fetch('/api/personality/set', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: id, name: personality ?? '' }),
      credentials: 'include',
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error((data as { error?: string }).error || 'Failed to update session personality');
    }
    set((state) => ({
      sessions: state.sessions.map((s) =>
        s.session_id === id ? { ...s, personality } : s
      ),
      currentSession:
        state.currentSession?.session_id === id
          ? { ...state.currentSession, personality }
          : state.currentSession,
    }));
  },

  /** Bump delegateChildrenVersion to trigger sidebar refresh of delegate children cache */
  bumpDelegateChildrenVersion: () => {
    set((state) => ({ delegateChildrenVersion: state.delegateChildrenVersion + 1 }));
  },
}));
