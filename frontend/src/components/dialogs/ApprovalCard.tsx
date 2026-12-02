import { useEffect, useState, useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { useModeStore } from '@/stores/useModeStore';
import { useApprovalStore } from '@/stores/useApprovalStore';
import { useSettingsStore } from '@/stores/useSettingsStore';
import { approvalService } from '@/services/api';
import { showInfoCard } from '@/components/dialogs/InfoCard';
import i18n from '@/i18n/config';
import type { ApprovalRequest } from '@/types';

// Per-session Map for approval state storage.
// Keys are session IDs, values include the approval detail plus a receivedAt
// timestamp so the auto-deny timeout can be computed from receipt time, not
// from when the card became visible (which may be much later if the user
// switched away and back).
interface StoredApproval {
  detail: ApprovalRequest;
  receivedAt: number;
}
const _approvals = new Map<string, StoredApproval>();

// Bounded per-session memory of approval ids that can no longer answer
// (dismissed, responded, or resolved) so replay cannot resurrect them.
const _dismissed = new Map<string, string[]>();
const DISMISSED_CAP = 50;

/** Remember an approval id as no longer answerable for this session. */
function _recordDismissed(sid: string, id: string): void {
  let list = _dismissed.get(sid);
  if (!list) {
    list = [];
    _dismissed.set(sid, list);
  }
  if (list.includes(id)) return;
  list.push(id);
  while (list.length > DISMISSED_CAP) list.shift();
}

/** True when this approval id can no longer answer for this session. */
function _isDismissed(sid: string, id: string): boolean {
  return (_dismissed.get(sid) ?? []).includes(id);
}

// Current session ID
let _currentSessionId: string | null = null;

// Visible-change callback
let _onVisibleChange: ((visible: boolean) => void) | null = null;

// Internal setters — set by the React component on mount, cleared on unmount
let _renderApproval: ((approval: ApprovalRequest | null) => void) | null = null;
let _renderVisible: ((v: boolean) => void) | null = null;

/** Register a callback that fires when card visibility changes. */
export function onApprovalCardVisibleChange(fn: (visible: boolean) => void): () => void {
  _onVisibleChange = fn;
  return () => { _onVisibleChange = null; };
}

/** Notify ApprovalCard of a session change. */
export function setApprovalCardCurrentSessionId(sessionId: string | null) {
  _currentSessionId = sessionId;
  if (sessionId) {
    const stored = _approvals.get(sessionId);
    if (stored) {
      _renderApproval?.(stored.detail);
      _renderVisible?.(true);
      _onVisibleChange?.(true);
    } else {
      _renderVisible?.(false);
      _onVisibleChange?.(false);
    }
  } else {
    _renderVisible?.(false);
    _onVisibleChange?.(false);
  }
}

// ── Module-level approval event listener ────────────────────────────────
// Registered ONCE at module scope so it survives component mount/unmount.
// If the user switches away from the chat view (unmounting ApprovalCard),
// incoming approvals are still captured into _approvals and will be
// restored when the user returns.

function _handleApproval(e: CustomEvent) {
  const currentMode = useModeStore.getState().currentMode;
  const detail = e.detail as ApprovalRequest;
  const sid = detail._session_id || '';

  // A dismissed/responded/resolved id can never answer again — never
  // re-store or re-show it on replay.
  if (detail.approval_id && _isDismissed(sid, detail.approval_id)) return;

  // Same id already stored → duplicate delivery. Leave receivedAt and
  // rendering untouched so the countdown stays anchored to first delivery.
  const existing = _approvals.get(sid);
  if (existing && detail.approval_id && existing.detail.approval_id === detail.approval_id) {
    return;
  }

  // Always store — even if we can't display it right now
  _approvals.set(sid, { detail, receivedAt: Date.now() });

  // YOLO mode: auto-approve without showing the card
  if (currentMode === 'yolo') {
    if (sid) {
      approvalService.respond(sid, 'session', detail.approval_id)
        .then(() => {
          // The approval is answered — remember it so a replay cannot
          // resurrect it.
          if (detail.approval_id) _recordDismissed(sid, detail.approval_id);
        })
        .catch(() => {});
    }
    return;
  }

  // Only display if this approval is for the current session AND the
  // component is mounted (_renderApproval is non-null).
  if (sid === _currentSessionId && _renderApproval) {
    _renderApproval(detail);
    _renderVisible?.(true);
    _onVisibleChange?.(true);
  }
}

window.addEventListener('approval-required', _handleApproval as EventListener);

// Dismiss an approval card as soon as the backend resolves it (responded,
// cancelled, or timed out) so the UI never lingers past its lifecycle.
function _handleApprovalResolved(e: CustomEvent) {
  const detail = e.detail as { _session_id?: string; approval_id?: string; reason?: string };
  const sid = detail._session_id || '';
  const stored = _approvals.get(sid);
  const matches = stored && (!detail.approval_id || !stored.detail.approval_id
    || stored.detail.approval_id === detail.approval_id);
  if (detail.approval_id) _recordDismissed(sid, detail.approval_id);
  if (!matches) return;
  // A session-scoped resolution (reason 'stream-ended') carries no
  // approval_id, and the backend stamps NO resolution marker for a
  // cancelled turn — so the replayed `approval` event is not filtered out
  // by the server. Remember the stored id as dismissed, otherwise the
  // replay resurrects the card with a fresh countdown.
  if (!detail.approval_id && stored.detail.approval_id) {
    _recordDismissed(sid, stored.detail.approval_id);
  }
  _approvals.delete(sid);
  if (sid === _currentSessionId) {
    _renderApproval?.(null);
    _renderVisible?.(false);
    _onVisibleChange?.(false);
    if (detail.reason === 'timeout') {
      showInfoCard(sid, i18n.t('chat:approval.timeout'));
    }
  }
}
window.addEventListener('approval-resolved', _handleApprovalResolved as EventListener);
// ────────────────────────────────────────────────────────────────────────

export default function ApprovalCard() {
  const { t } = useTranslation('chat');
  const [visible, setVisible] = useState(false);
  const [approval, setApproval] = useState<ApprovalRequest | null>(null);
  const [loading, setLoading] = useState<string | null>(null);

  // Wire React state setters into the module-level singletons.
  // On mount, also check if there's a pending approval for the current
  // session that arrived while the component was unmounted.
  useEffect(() => {
    _renderApproval = (a: ApprovalRequest | null) => {
      setApproval(a);
    };
    _renderVisible = (v: boolean) => {
      setVisible(v);
    };

    // Restore any pending approval that arrived while we were unmounted
    const stored = _currentSessionId ? _approvals.get(_currentSessionId) : undefined;
    if (stored && !visible) {
      setApproval(stored.detail);
      setVisible(true);
      _onVisibleChange?.(true);
    }

    return () => {
      _renderApproval = null;
      _renderVisible = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleRespond = async (choice: 'once' | 'session' | 'deny') => {
    if (!approval) return;

    setLoading(choice);
    try {
      const res = await approvalService.respond(approval._session_id || '', choice, approval.approval_id);
      // `applied` is false when the backend had nothing left to resolve:
      // the click was a no-op on an approval that had already died.
      // Absent `applied` (older backend) counts as applied.
      const applied = res.applied !== false;
      const sid = approval._session_id || '';
      if (approval.approval_id) _recordDismissed(sid, approval.approval_id);
      if (applied && choice === 'session') {
        const patterns = approval.pattern_keys || (approval.pattern_key ? [approval.pattern_key] : []);
        if (patterns.length > 0) {
          useApprovalStore.getState().addApproved(patterns);
        }
      }
      if (!applied) {
        showInfoCard(sid, t('approval.timeout'));
      }
      _approvals.delete(sid);
      setVisible(false);
      setApproval(null);
      _onVisibleChange?.(false);
    } catch (err) {
      alert(`Failed to respond: ${(err as Error).message}`);
    } finally {
      setLoading(null);
    }
  };

  const approvalTimeoutSec = useSettingsStore((s) => s.settings?.approval_timeout_sec);
  const timeoutSec = useMemo(() => {
    const v = parseInt(approvalTimeoutSec ?? '60', 10);
    return Math.max(1, isNaN(v) ? 60 : v);
  }, [approvalTimeoutSec]);

  // Auto-dismiss after timeout.
  // The countdown is based on when the approval was RECEIVED (receivedAt),
  // not when the card became visible.  This prevents the card from showing
  // a full timeout period when the user returns to a session long after the
  // approval was sent.
  useEffect(() => {
    if (!visible || !approval) return;

    const sid = approval._session_id || '';
    const stored = _approvals.get(sid);
    const elapsed = stored ? Date.now() - stored.receivedAt : 0;
    const remaining = Math.max(0, timeoutSec * 1000 - elapsed);

    if (remaining <= 0) {
      // Already expired — deny immediately without flashing the card
      handleRespond('deny');
      return;
    }

    const timer = setTimeout(() => {
      handleRespond('deny');
    }, remaining);
    return () => clearTimeout(timer);
  }, [visible, approval, handleRespond, timeoutSec]);

  if (!visible || !approval) return null;

  return (
    <div className={`bg-task-card ${visible ? 'visible' : ''}`}>
      <div className="bg-task-inner">
        <div className="bg-task-content">
          <div className="bg-task-desc">
            <span>{t('approval.title')}</span>
            {approval.command && (
              <code style={{ fontSize: 13, wordBreak: 'break-all', marginTop: 4, display: 'block' }}>{approval.command}</code>
            )}
          </div>
          <div className="bg-task-sider">
            <div className="bg-task-btns" style={{ flexDirection: 'column' }}>
              <button className="bg-task-btn" onClick={() => handleRespond('once')} disabled={!!loading}>
                {loading === 'once' ? '...' : t('approval.once')}
              </button>
              <button className="bg-task-btn" onClick={() => handleRespond('session')} disabled={!!loading}>
                {loading === 'session' ? '...' : t('approval.session')}
              </button>
              <button className="bg-task-btn" onClick={() => handleRespond('deny')} disabled={!!loading}>
                {loading === 'deny' ? '...' : t('approval.deny')}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
