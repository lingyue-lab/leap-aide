import { useEffect } from 'react';
import { ts } from '@/utils/logTs';
import { addNotifyListener } from '@/stores/notifyManager';
import { useSessionStore } from '@/stores/useSessionStore';

// The chat-panel flag lives in utils/panelTabs so that stores/notifyManager
// can read it without importing this hook (useStreamNotify already imports
// notifyManager — the reverse import would be a cycle). Re-exported here so
// the public API of this module stays unchanged.
export { setChatPanelActive, isChatPanelActive } from '@/utils/panelTabs';

/**
 * Subscribe to session-level stream notifications via notifyManager (WebSocket).
 *
 * Flow:
 *   - begin_stream → update session's active_stream_id in store
 *
 * Stream completion is handled by the 'done' event in the replay channel
 * (streamManager.handleReplayEvent). Sidebar breathing indicator is driven
 * by active_stream_id in upsert_session.
 */
export function useStreamNotify(sessionId: string | null) {
  useEffect(() => {
    if (!sessionId) return;

    const unsub = addNotifyListener((event, data) => {
      if (data.session_id !== sessionId) return;

      if (event === 'begin_stream' && data.stream_id) {
        console.log(`[${ts()}] [NOTIFY] begin_stream for session=${data.session_id}, stream=${data.stream_id}`);
        // Update session's active_stream_id directly.
        // refreshFromBackend will check this after loadSession completes.
        useSessionStore.getState().updateCurrentSession({
          active_stream_id: data.stream_id,
        });
      }
    });

    return unsub;
  }, [sessionId]);
}
