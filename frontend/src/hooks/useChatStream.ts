import { useCallback, useEffect, useRef, startTransition } from 'react';
import { chatService } from '@/services/api';
import { useChatStore } from '@/stores/useChatStore';
import { useSessionStore } from '@/stores/useSessionStore';
import { showBackgroundTaskCard } from '@/components/dialogs/BackgroundTaskCard';
import { showInfoCard, dismissInfoCard } from '@/components/dialogs/InfoCard';
import { refreshGoalStatus } from '@/components/chat/GoalStatusBar';
import { wsManager } from '@/stores/wsManager';
import * as StreamManager from '@/stores/streamManager';
import { useIsBusy } from '@/utils/sessionBusy';
import type { SessionStreamState } from '@/stores/streamManager';

// Pre-flight compression: reload the session when compression completes.
// Module-level listener (not inside React lifecycle) so Rollup doesn't
// tree-shake it as dead code.
window.addEventListener('compressed-reload', ((ev: Event) => {
  const { sessionId: sid } = (ev as CustomEvent).detail || {};
  if (!sid) return;
  // Defer to ensure stores are initialized
  Promise.resolve().then(async () => {
    const sessionStore = useSessionStore.getState();
    if (sid !== sessionStore.currentSessionId) return;
    await sessionStore.loadSession(sid);
    const session = useSessionStore.getState().currentSession;
    if (session?.messages) {
      // The backend pops the optimistic user message from s.messages at
      // compression time (before run_conversation re-adds it), so the
      // reloaded list is missing the pending user.  Re-add it so the just-
      // sent user bubble doesn't flicker out during the streaming window.
      const msgs = [...session.messages];
      const pending = session.pending_user_message;
      const last = msgs[msgs.length - 1];
      if (pending && !(last?.role === 'user' && typeof last.content === 'string' && last.content === pending)) {
        msgs.push({
          role: 'user',
          content: pending,
          timestamp__webui: session.pending_user_message_ts ?? (Date.now() / 1000),
          ...(session.pending_original_message ? { original_content__webui: session.pending_original_message } : {}),
        });
      }
      useChatStore.getState().setMessages(msgs);
      StreamManager.replaceSessionMessages(sid, msgs);
    }
  });
}) as EventListener);

/**
 * useChatStream
 *
 * Thin React adapter over the global StreamManager.
 *
 * - startStream: starts a background SSE stream via StreamManager.
 *   The stream continues even if the user switches sessions.
 * - cancelStream: cancels a stream (closes EventSource + calls backend).
 * - The hook subscribes to StreamManager changes and syncs them into
 *   useChatStore via updateSessionCache, so:
 *     • background sessions accumulate tokens in their cache slice
 *     • the active (displayed) session is updated live in the store
 */
export function useChatStream() {
  const { updateSessionCache, setActiveStreamId } = useChatStore();
  const { updateCurrentSession, loadSession } = useSessionStore();

  // ── Guard against duplicate timestamps POST ─────────────────────────────
  // When startTransition defers a doUpdate() call from the initial _notify
  // (streaming:true), it can race with the synchronous done-event doUpdate()
  // (streaming:false, completedAt).  Both eventually fire and may trigger
  // duplicate POST /api/session/timestamps requests.
  const _postedCompletions = useRef<Set<string>>(new Set());

  // ── Guard against duplicate loadSession after cancel ────────────────────
  // When cancelStream calls loadSession, the subsequent stream_end event
  // may trigger another loadSession that overwrites the cancel result
  // (including [User interrupted]).  Track cancelled session IDs to skip
  // the redundant reload.
  const _canceledSessionIds = useRef<Set<string>>(new Set());

  // ── Subscribe to StreamManager events ──────────────────────────────────────
  useEffect(() => {
    const unsubscribe = StreamManager.subscribe(
      (sessionId: string, state: SessionStreamState) => {
        // Important state changes (stream start/end/error) update synchronously
        const isImportantUpdate = !state.streaming || state.completedAt != null;

        const doUpdate = () => {
          updateSessionCache(sessionId, {
            messages: state.messages,
            toolCalls: state.toolCalls,
            busy: state.busy,
            activeStreamId: state.streaming ? state.streamId : null,
            lastUsage: state.lastUsage ?? null,
          });

          // ── Queue state consistency check ────────────────────────────────
          // When the agent becomes idle (busy → false), verify that
          // queuedMessages matches the actual ghost messages.  This is a
          // state-based safety net that catches stale queue state regardless
          // of which event path led to the inconsistency.
          const chatState = useChatStore.getState();
          const ghostCount = chatState.messages.filter(m => m._queued).length;
          if (!state.busy) {
            if (chatState.queuedMessages.length !== ghostCount) {
              if (ghostCount === 0) {
                // No ghosts in chat → queue should be empty
                chatState.clearQueuedMessages();
              } else {
                // Ghosts exist but queue is desynced → trim stale ghosts
                const cleaned = chatState.messages.filter(m => !m._queued);
                useChatStore.setState({ messages: cleaned });
                chatState.clearQueuedMessages();
              }
            }
          }

          // When a stream finishes and it's the active session, promote the
          // front queued message (it's now being dequeued by the backend).
          if (!state.streaming && state.completedAt) {
            const currentId = useSessionStore.getState().currentSessionId;
            if (currentId === sessionId) {
              const store = useChatStore.getState();
              if (store.queuedMessages.length > 0) {
                // Identify the front ghost by text content (not _queue_position,
                // which becomes stale after promoteQueuedMessages shifts the array).
                const frontText = store.queuedMessages[0]?.text;
                const filtered = store.messages.filter(
                  (m) => !(m._queued && typeof m.content === 'string' && m.content === frontText)
                );
                useChatStore.setState({ messages: filtered });
                store.promoteQueuedMessages();
              }

              // ── Dedup: prevent duplicate loadSession for the same completion ──
              const _completionKey = `${sessionId}@${state.completedAt}`;
              if (_postedCompletions.current.has(_completionKey)) {
                return;
              }
              if (_canceledSessionIds.current.has(sessionId)) {
                _canceledSessionIds.current.delete(sessionId);
                return;
              }
              _postedCompletions.current.add(_completionKey);

              const doPostAndLoad = async () => {
                const loaded = await loadSession(sessionId);
                // Keep the live buffer rather than replacing it with the stub
                // or a partial snapshot when the reload failed (loadSession
                // retries internally and reports false).
                if (!loaded) return;

                if (useSessionStore.getState().currentSessionId !== sessionId) return;
                const session = useSessionStore.getState().currentSession;
                const storeAfterLoad = useChatStore.getState();
                if (session?.messages) {
                  // Preserve ONLY queued ghosts (⏳). Steered messages (↪)
                  // are intentionally dropped — their content is already
                  // persisted in the tool output's OUT-OF-BAND USER MESSAGE block.
                  const remainingGhosts = storeAfterLoad.messages.filter(m => m._queued);

                  // Backend messages now carry timestamp__webui from streaming.
                  const merged = [...session.messages];
                  // A failed turn may leave the user message only in
                  // pending_user_message — merge it so the completion reload
                  // does not swallow the just-sent bubble (issue #38).
                  const pendingMsg = session.pending_user_message;
                  if (pendingMsg && typeof pendingMsg === 'string') {
                    const last = merged[merged.length - 1];
                    if (!(last?.role === 'user' && typeof last.content === 'string' && last.content === pendingMsg)) {
                      merged.push({
                        role: 'user',
                        content: pendingMsg,
                        timestamp__webui: session.pending_user_message_ts ?? (Date.now() / 1000),
                        ...(session.pending_original_message
                          ? { original_content__webui: session.pending_original_message }
                          : {}),
                      });
                    }
                  }
                  merged.push(...remainingGhosts);
                  useChatStore.getState().setMessages(merged);
                  // Keep streamManager in sync so any deferred startTransition
                  // updates don't push stale _sessionStates (empty tools) back.
                  StreamManager.replaceSessionMessages(sessionId, merged);

                  // Sync queuedMessages state with actual ghost count.
                  // If no ghosts remain, the queue is fully drained.
                  if (remainingGhosts.length === 0) {
                    storeAfterLoad.clearQueuedMessages();
                  }
                }
                if (session?.tool_calls) {
                  useChatStore.getState().setToolCalls(session.tool_calls);
                }
                // Sync the sidebar session list title from the reloaded session
                if (session?.title) {
                  useSessionStore.getState().updateSessionListTitle?.(sessionId, session.title);
                }

                // ── Reconnect to dequeued stream ──────────────────────────
                // When a stream finishes and there are still queued messages,
                // the backend's _dequeue_next has already started a new stream
                // for the next queued message. We must attach an SSE connection
                // to it so the frontend receives its completion event and can
                // continue draining the queue.
                const activeStreamId = session?.active_stream_id;
                const pendingMsg = session?.pending_user_message;
                const pendingOriginalMsg = session?.pending_original_message ?? undefined;
                const pendingUserMsgTs = session?.pending_user_message_ts ?? undefined;
                if (activeStreamId && pendingMsg) {
                  try {
                    const status = await chatService.checkStreamStatus(activeStreamId);
                    if (status.active) {
                      StreamManager.reconnectStream(
                        sessionId,
                        activeStreamId,
                        pendingMsg,
                        session?.messages ?? [],
                        pendingOriginalMsg,
                        pendingUserMsgTs,
                      );
                      // StreamManager.reconnectStream sets busy=true,
                      // streaming=true internally.  The subscriber propagates
                      // to useChatStore.  No direct setState needed.
                    }
                  } catch (e) {
                  }
                }
              };
              doPostAndLoad();
            }
          }
        };

        if (isImportantUpdate) {
          // Sync update for important events (stream done/error/start)
          doUpdate();
        } else {
          // Use startTransition for token updates — allows React to interrupt
          // this render if higher-priority work comes in (user interaction etc.)
          // This is the key fix: prevents token updates from blocking the main thread
          startTransition(doUpdate);
        }
      }
    );

    // Handle title updates from StreamManager (custom window event)
    const onTitle = (e: Event) => {
      const { sessionId, title } = (e as CustomEvent).detail;
      const currentId = useSessionStore.getState().currentSessionId;
      if (currentId === sessionId) {
        updateCurrentSession({ title });
      }
      // Update the session list entry regardless
      useSessionStore.getState().updateSessionListTitle?.(sessionId, title);
    };
    window.addEventListener('bg-stream-title', onTitle);

    // NOTE: bg-stream-done listener is now in useStreamNotify (registered at
    // App level) so it persists across tab switches. We only keep the title
    // listener here because it needs the updateCurrentSession callback.

    return () => {
      unsubscribe();
      window.removeEventListener('bg-stream-title', onTitle);
    };

    return () => {
      unsubscribe();
      window.removeEventListener('bg-stream-title', onTitle);
    };
  }, [updateSessionCache, updateCurrentSession, loadSession]);

  // ── startStream ────────────────────────────────────────────────────────────
  const startStream = useCallback(async (
    sessionId: string,
    message: string,
    model: string,
    workspace?: string,
    attachments?: string[],
    mode?: string,
  ) => {
    // Ensure WS is alive before starting a stream — the backend sends
    // begin_stream via WS, and _send() silently drops if disconnected.
    wsManager.ensureConnected();

    // A previous failed turn may have left an error InfoCard up — clear it so
    // the new attempt starts clean (issue #38). Interrupt mode overwrites the
    // card with its own spinner below, so it does not need the dismiss.
    if (mode !== 'interrupt') {
      dismissInfoCard(sessionId);
    }

    // Clear the error of the previous attempt: the welcome state renders it
    // as a banner, and a stale one would linger after a successful retry.
    useChatStore.getState().setLastError(null);

    const store = useChatStore.getState();

    // For interrupt mode: show a spinner while the backend cancels the old
    // stream and starts the new one synchronously.  The backend cancel_stream
    // writes [User interrupted] and clears the session before the new agent
    // starts, so we don't need to stop the SSE ourselves — it will be
    // cleaned up by the backend's stream_end event.
    if (mode === 'interrupt') {
      showInfoCard(sessionId, '中断中...', { loading: true, noDismiss: true });
    }

    // Optimistically add the user message to the live display.
    // For slash commands, defer — dispatch determines whether the
    // message should appear (card commands show no user message at all).
    const isSlash = message.startsWith('/');
    if (!isSlash) {
      store.addMessage({
        role: 'user',
        content: message,
        attachments,
        timestamp: Date.now() / 1000,
      });
    }
    // Set busy immediately to control composer input (queue/steer modes).
    // StreamManager.startSessionStream also sets busy=true when the begin_stream
    // notification arrives; this early set prevents double-submission in the gap.
    store.setBusy(true);

    // ── Slash commands: show loading card immediately, support cancel ──
    let abortController: AbortController | undefined;
    if (isSlash) {
      abortController = new AbortController();
      showInfoCard(sessionId, "Running command...", {
        loading: true,
        onDismiss: () => abortController?.abort(),
      });
    }

    // For interrupt mode: register pending load BEFORE the HTTP request so that
    // startSessionStream (triggered by begin_stream during the request) waits
    // for loadSession to complete before reading useChatStore.
    if (mode === 'interrupt') {
      StreamManager.beginPendingLoad(sessionId);
    }

    // ── Slash commands: dispatch first to determine response type ──
    // Dispatch resolves whether this is a direct command (/help, /model, etc.)
    // or a streaming command (skills, /retry, /undo).  For streaming commands,
    // we add the user message to the store BEFORE calling start so that the
    // begin_stream WS notification finds seedMessages already complete.
    let originalMsg: string | undefined;
    if (isSlash) {
      try {
        const dispatchResult = await chatService.dispatchCommand(
          sessionId, message, abortController?.signal,
        );

        if (dispatchResult.action === 'direct') {
          // Direct commands: handle response, no streaming
          dismissInfoCard(sessionId);
          const update = dispatchResult.session_update as Record<string, unknown> | undefined;

          if (update?.background_session) {
            const bg = update.background_session as {
              session_id: string; title: string; created_at: number; workspace?: string;
              stream_id: string; prompt: string;
            };
            showBackgroundTaskCard(sessionId, bg);
            const sStore = useSessionStore.getState();
            const entry = {
              session_id: bg.session_id, title: bg.title,
              created_at: bg.created_at, pinned: false, workspace: bg.workspace,
            };
            const current = sStore.sessions || [];
            if (!current.some((s) => s.session_id === bg.session_id)) {
              useSessionStore.setState({ sessions: [entry, ...current] });
            }
            sStore.loadSessions().catch(() => {});
            return;
          }

          if (update?._as_card) {
            if (update.model) {
              const { updateSessionModel: _usm } = useSessionStore.getState();
              _usm(sessionId, update.model as string).catch(() => {});
            }
            if (update.title) {
              const { updateCurrentSession, loadSessions: _ls2 } = useSessionStore.getState();
              updateCurrentSession({ title: update.title as string });
              _ls2().catch(() => {});
            }
            if (typeof update.show_reasoning === 'boolean') {
              store.setShowReasoning(update.show_reasoning as boolean);
            }
            if ('reasoning_effort' in (update as Record<string, unknown>)) {
              const { updateSessionReasoningEffort: _usre } = useSessionStore.getState();
              _usre(sessionId, (update as Record<string, unknown>).reasoning_effort as string | null).catch(() => {});
            }
            if ('personality' in (update as Record<string, unknown>)) {
              const { updateSessionPersonality: _usp } = useSessionStore.getState();
              _usp(sessionId, (update as Record<string, unknown>).personality as string | null).catch(() => {});
            }
            if ('service_tier' in (update as Record<string, unknown>)) {
              const { updateCurrentSession: _ucs } = useSessionStore.getState();
              _ucs({ service_tier: (update as Record<string, unknown>).service_tier as string | null });
            }
            showInfoCard(sessionId, dispatchResult.content || '');
            refreshGoalStatus();
            return;
          }

          // Normal direct commands: add messages to chat history
          store.addMessage({
            role: 'user',
            content: message,
            attachments,
            timestamp: Date.now() / 1000,
          });
          store.addMessage({
            role: 'assistant',
            content: dispatchResult.content || '',
            timestamp: Date.now() / 1000,
          });

          if (update) {
            if (update.model) {
              const { updateSessionModel } = useSessionStore.getState();
              updateSessionModel(sessionId, update.model as string).catch(() => {});
            }
            if (update.title) {
              const { updateCurrentSession, loadSessions } = useSessionStore.getState();
              updateCurrentSession({ title: update.title as string });
              loadSessions().catch(() => {});
            }
            if (update.cleared) {
              const { loadSession } = useSessionStore.getState();
              loadSession(sessionId).catch(() => {});
            }
            if ('personality' in (update as Record<string, unknown>)) {
              const { updateSessionPersonality: _usp } = useSessionStore.getState();
              _usp(sessionId, (update as Record<string, unknown>).personality as string | null).catch(() => {});
            }
            if ('service_tier' in (update as Record<string, unknown>)) {
              const { updateCurrentSession: _ucs } = useSessionStore.getState();
              _ucs({ service_tier: (update as Record<string, unknown>).service_tier as string | null });
            }
            if (update.new_session_id) {
              const newSid = update.new_session_id as string;
              window.history.replaceState(null, '', `?session=${encodeURIComponent(newSid)}`);
              const { loadSession, selectSession, loadSessions } = useSessionStore.getState();
              selectSession(newSid);
              loadSession(newSid).catch(() => {});
              loadSessions().catch(() => {});
            }
          }
          return;
        }

        // proceed: streaming path — add user message BEFORE calling start
        dismissInfoCard(sessionId);
        store.addMessage({
          role: 'user',
          content: dispatchResult.original_msg || message,
          attachments,
          timestamp: Date.now() / 1000,
          ...(dispatchResult.message !== (dispatchResult.original_msg || message)
            ? { original_content__webui: dispatchResult.original_msg || message }
            : {}),
        });

        // Use transformed message and forced mode from dispatch
        message = dispatchResult.message || message;
        if (dispatchResult.mode) mode = dispatchResult.mode;
        originalMsg = dispatchResult.original_msg;
      } catch (err) {
        // Dispatch failed — show error and abort
        dismissInfoCard(sessionId);
        if ((err as Error).name === 'AbortError') {
          showInfoCard(sessionId, "Command cancelled.");
          return;
        }
        const errorMsg = (err as Error).message || 'Unknown error';
        store.setLastError(errorMsg);
        store.addMessage({
          role: 'assistant',
          content: `**Error:** ${errorMsg}`,
          timestamp: Date.now() / 1000,
        });
        return;
      }
    }

    try {
      // Start the chat on the backend (pure HTTP, no state changes).
      // In welcome-state first send, the placeholder sessionId is not in SESSIONS,
      // so the backend's _handle_chat_start auto-creates a real session and
      // returns its real session_id.  We promote before continuing so the rest
      // of the stream lifecycle (cache keys, sidebar row, cancel button) all
      // reference the real id, not the placeholder.
      const result = await StreamManager.submitStreamRequest(
        sessionId, message, model, workspace, attachments, mode,
        abortController?.signal, originalMsg,
      );

      const realSid = result.session_id ?? sessionId;
      // Mark promoting state so WelcomeState can show a spinner (B.6).
      // Set true for any path where a placeholder is being swapped, then
      // cleared in the finally block below.
      const _willPromote = realSid !== sessionId;
      if (_willPromote) {
        useSessionStore.getState().setPendingNewSessionPromoting?.(true);
      }
      try {
        if (_willPromote) {
          // Welcome-state promotion: prefer the session embedded in the
          // /api/chat/start response (B.1/B.2 — saves one HTTP round trip
          // and cuts the perceived latency of the placeholder → real swap).
          // Fall back to GET /api/session when the embedded session is
          // missing (older backend builds).
          const embedded = result.session;
          if (embedded && embedded.session_id === realSid) {
            useSessionStore.getState().promotePendingToReal(embedded);
          } else {
            try {
              const resp = await fetch(
                `/api/session?session_id=${encodeURIComponent(realSid)}`,
                { credentials: 'include' }
              );
              if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
              const { session: realSession } = await resp.json();
              if (realSession && realSession.session_id === realSid) {
                useSessionStore.getState().promotePendingToReal(realSession);
              }
            } catch {
              // Promote failure shouldn't break the stream; the backend
              // will continue streaming under the real sid and the
              // StreamManager subscribe path will eventually reconcile.
            }
          }
        }
      } finally {
        if (_willPromote) {
          useSessionStore.getState().setPendingNewSessionPromoting?.(false);
        }
      }

      // Handle queued/steered responses (no stream_id)
      if (result.queued || result.steered) {
        // Strip slash-command prefix so the message shows the actual prompt,
        // not "/queue review the code". The backend already stores the clean
        // prompt in the queue / steers it directly.
        let cleanMsg = message;
        if (cleanMsg.startsWith('/queue ')) cleanMsg = cleanMsg.slice(7);
        else if (cleanMsg.startsWith('/steer ')) cleanMsg = cleanMsg.slice(7);
        else if (cleanMsg.startsWith('/q ')) cleanMsg = cleanMsg.slice(3);

        if (result.queued) {

          // The optimistic user message may have been overwritten by
          // StreamManager token events during the await above. Use a
          // fresh state snapshot and re-add the ghost if necessary.
          const freshState = useChatStore.getState();
          const freshMessages = freshState.messages;
          const lastIdx = freshMessages.length - 1;
          const lastMsg = lastIdx >= 0 ? freshMessages[lastIdx] : null;
          const ghostExists = lastMsg?.role === 'user' && lastMsg.content === message;

          if (ghostExists) {
            // Mark the existing optimistic message as queued
            const updatedMessages = [...freshMessages];
            updatedMessages[lastIdx] = {
              ...updatedMessages[lastIdx],
              content: cleanMsg,
              _queued: true,
              _queue_position: result.queue_position,
              // Carry steer fallback reason so MessageRow can show it
              _steered: !!result.steer_fallback ? true : undefined,
            };
            useChatStore.setState({ messages: updatedMessages });
          } else {
            // Optimistic message was lost or never added (slash cmd) — re-add as ghost
            useChatStore.getState().addMessage({
              role: 'user',
              content: cleanMsg,
              attachments,
              timestamp: Date.now() / 1000,
              _queued: true,
              _queue_position: result.queue_position,
              _steered: !!result.steer_fallback ? true : undefined,
            });
          }
          // Track in queue state
          freshState.addQueuedMessage({
            position: result.queue_position ?? 0,
            text: cleanMsg,
            attachments,
          });
        }

        if (result.steered) {
          // Steer succeeded — message was injected into the running agent.
          const freshState = useChatStore.getState();
          const freshMessages = freshState.messages;
          const lastIdx = freshMessages.length - 1;
          const lastMsg = lastIdx >= 0 ? freshMessages[lastIdx] : null;
          const ghostExists = lastMsg?.role === 'user' && lastMsg.content === message;

          if (ghostExists) {
            // Mark the existing optimistic message as steered
            const updatedMessages = [...freshMessages];
            updatedMessages[lastIdx] = {
              ...updatedMessages[lastIdx],
              content: cleanMsg,
              _steered: true,
            };
            useChatStore.setState({ messages: updatedMessages });
          } else if (isSlash) {
            // No optimistic message — add ghost steered indicator
            useChatStore.getState().addMessage({
              role: 'user',
              content: cleanMsg,
              attachments,
              timestamp: Date.now() / 1000,
              _steered: true,
            });
          }
        }

        // Queued/steered: the running stream continues.  Busy state is
        // managed by StreamManager — no explicit setBusy needed.
        return;
      }

      const stream_id = result.stream_id!;

      // Record active stream id on the store (for cancel button)
      setActiveStreamId(stream_id);

      // For interrupt mode: backend has already cancelled the old stream
      // synchronously (writing [User interrupted]) and started a new one.
      // Reload from backend to get the authoritative baseline.
      if (mode === 'interrupt') {
        StreamManager.stopBackgroundStream(sessionId);
        dismissInfoCard(sessionId);
        await loadSession(sessionId);
        StreamManager.endPendingLoad(sessionId);
      }

      // State initialization is handled by startSessionStream() via the
      // begin_stream WebSocket notification — no explicit call needed here.

    } catch (err) {
      // Dismiss any interrupt-mode spinner and clear pending load guard
      if (mode === 'interrupt') {
        dismissInfoCard(sessionId);
        StreamManager.endPendingLoad(sessionId);
      }
      // The request failed before reaching the streaming path.
      store.setAbortController(null);
      // AbortError from user dismissing the loading card — just dismiss silently
      if ((err as Error).name === 'AbortError') {
        showInfoCard(sessionId, "Command cancelled.");
        return;
      }
      const errorMsg = (err as Error).message || 'Unknown error';
      store.setLastError(errorMsg);
      store.addMessage({
        role: 'assistant',
        content: `**Error:** ${errorMsg}`,
        timestamp: Date.now() / 1000,
      });
    }
  }, [setActiveStreamId]);

  // ── cancelStream ──────────────────────────────────────────────────────────
  const cancelStream = useCallback(async (streamId: string) => {
    // Find which session owns this stream
    const sessionId = StreamManager.getActiveSessionIds().find((sid) => {
      const s = StreamManager.getSessionStreamState(sid);
      return s?.streamId === streamId;
    });

    if (!sessionId) return;

    // Show a non-dismissible spinner InfoCard while awaiting the backend.
    // This also sets cardVisible=true which disables the composer naturally.
    showInfoCard(sessionId, '取消中...', { loading: true, noDismiss: true });

    // Freeze UI (messages snapshot + suppress approval/clarify cards).
    useChatStore.getState().setCanceling(true);

    // Await backend cancel synchronously so the session is fully cleaned up
    // before we reload.  This avoids the race between cancel_stream and the
    // agent thread that can leave s.messages in an inconsistent state.
    try {
      await chatService.cancelStream(streamId);
    } catch (err) {
      // Backend cancel may fail transiently (network, etc.) — log and continue
      // with client-side cleanup regardless.
      console.warn('Backend cancel failed:', err);
    }

    // Guard: user may have switched sessions or refreshed during the await.
    // If the current session changed, just clean up without touching the
    // new session's state.
    const currentId = useSessionStore.getState().currentSessionId;
    if (currentId !== sessionId) {
      StreamManager.stopBackgroundStream(sessionId);
      StreamManager.clearSessionStream(sessionId);
      useChatStore.getState().setCanceling(false);
      dismissInfoCard(sessionId);
      return;
    }

    // Stop the front-end SSE connection.  stopBackgroundStream sets
    // busy=false, streaming=false in StreamManager; the subscriber
    // propagates the clear to useChatStore automatically.
    StreamManager.stopBackgroundStream(sessionId);

    // Reset abort state (busy is managed by StreamManager)
    useChatStore.getState().setAbortController(null);

    // Clear stale StreamManager state and unfreeze UI
    StreamManager.clearSessionStream(sessionId);
    useChatStore.getState().setCanceling(false);

    // Reload session from backend to get the cleaned-up message state.
    // Mark as cancelled so the subsequent stream_end completion callback
    // skips its own loadSession (which would overwrite [User interrupted]).
    _canceledSessionIds.current.add(sessionId);
    await loadSession(sessionId);
    const session = useSessionStore.getState().currentSession;
    if (session?.messages) {
      useChatStore.getState().setMessages(session.messages);
    }
    if (session?.tool_calls) {
      useChatStore.getState().setToolCalls(session.tool_calls);
    }

    // Transition the spinner card to a dismissible result — same InfoCard,
    // same sessionId, just content changes from spinner (loading=true) to
    // the result message with a close button.
    showInfoCard(sessionId, '**任务已取消**\n\n中断的部分消息可能会被清除。');
  }, [loadSession]);

  const busy = useIsBusy();

  return { startStream, cancelStream, streaming: busy };
}
