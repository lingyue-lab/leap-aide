import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Icon } from '@/components/common/Icons';
import {
  StatusChip,
  probeLabelKey,
  probeTone,
} from '@/components/gateaura/GateAuraBadges';
import { InfoCard } from '@/components/gateaura/GateAuraCards';
import { useGateAuraStore } from '@/stores/useGateAuraStore';
import type { GateAuraProbeState } from '@/types';

function formatIso(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
}

function isAuthError(message: string): boolean {
  return /\b(401|403|unauthorized|forbidden)\b/i.test(message || '');
}

const VALUE_CLASS = 'text-base text-[var(--text)] break-words';

/** Read-only detail view for one registered A2A agent (never displays secrets). */
export default function GateAuraA2ADetail() {
  const { t } = useTranslation('common');
  const a2aAgents = useGateAuraStore((s) => s.a2aAgents);
  const selectedA2AAgentId = useGateAuraStore((s) => s.selectedA2AAgentId);
  const a2aActionBusy = useGateAuraStore((s) => s.a2aActionBusy);
  const saveA2AAgentToken = useGateAuraStore((s) => s.saveA2AAgentToken);
  const clearSelection = useGateAuraStore((s) => s.clearSelection);

  const agent = a2aAgents.find((item) => item.id === selectedA2AAgentId) ?? null;
  const authRejected = agent ? isAuthError(agent.probe.lastError) : false;

  const [editingToken, setEditingToken] = useState(authRejected);
  const [tokenDraft, setTokenDraft] = useState('');
  const [tokenSaved, setTokenSaved] = useState(false);
  const [tokenError, setTokenError] = useState('');

  useEffect(() => {
    setEditingToken(authRejected);
    setTokenDraft('');
    setTokenSaved(false);
    setTokenError('');
  }, [agent?.id, authRejected]);

  if (!agent) return null;

  const probeState = (agent.probe.state || 'unknown') as GateAuraProbeState;
  const probeLabel = String(
    t(probeLabelKey(probeState), { defaultValue: agent.probe.state }),
  );
  const authLabel =
    agent.auth.type === 'bearer'
      ? agent.auth.hasToken
        ? String(t('gateaura.a2a_auth_bearer_set'))
        : String(t('gateaura.a2a_auth_bearer_unset'))
      : String(t('gateaura.a2a_auth_none'));

  const handleSaveToken = async () => {
    const value = tokenDraft.trim();
    if (!value) return;
    setTokenError('');
    setTokenSaved(false);
    try {
      await saveA2AAgentToken(agent.id, value);
      setTokenDraft('');
      setTokenSaved(true);
      setEditingToken(false);
    } catch (err) {
      setTokenError(
        err && typeof err === 'object' && 'message' in err
          ? String((err as { message?: unknown }).message ?? err)
          : String(err),
      );
    }
  };

  const handleClearToken = async () => {
    setTokenError('');
    setTokenSaved(false);
    try {
      await saveA2AAgentToken(agent.id, '');
      setTokenDraft('');
    } catch (err) {
      setTokenError(
        err && typeof err === 'object' && 'message' in err
          ? String((err as { message?: unknown }).message ?? err)
          : String(err),
      );
    }
  };

  return (
    <div className="task-detail flex-1 flex flex-col overflow-hidden h-full">
      <div className="topbar">
        <button
          className="icon-btn flex-none mr-2"
          onClick={clearSelection}
          title={String(t('gateaura.back'))}
        >
          <Icon name="chevron_left" size={20} />
        </button>
        <div className="flex-1 min-w-0 overflow-hidden">
          <div className="topbar-title">{agent.id}</div>
          <div className="topbar-meta">{agent.description || 'A2A agent'}</div>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-4">
        <div style={{ maxWidth: 672, marginLeft: 'auto', marginRight: 'auto' }}>
          <div className="grid gap-3">
            <InfoCard label={String(t('gateaura.name'))}>
              <div className={VALUE_CLASS}>{agent.id}</div>
            </InfoCard>

            {agent.description && (
              <InfoCard label={String(t('gateaura.a2a_description'))}>
                <div className={VALUE_CLASS}>{agent.description}</div>
              </InfoCard>
            )}

            <InfoCard label={String(t('gateaura.a2a_endpoint'))}>
              <div className="text-base text-[var(--text)] font-mono break-all">
                {agent.url || '—'}
              </div>
            </InfoCard>

            <InfoCard label={String(t('gateaura.a2a_card_url'))}>
              <div className="text-base text-[var(--text)] font-mono break-all">
                {agent.agentCardUrl || '—'}
              </div>
            </InfoCard>

            <InfoCard label={String(t('gateaura.a2a_auth_type'))}>
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <div className={VALUE_CLASS}>
                  {authLabel}
                  {agent.hasLocalToken && (
                    <span className="ml-2 text-sm text-[var(--muted)]">
                      ({String(t('gateaura.a2a_local_token_set'))})
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  {agent.hasLocalToken && (
                    <button
                      className="cron-btn text-sm"
                      disabled={a2aActionBusy}
                      onClick={() => void handleClearToken()}
                    >
                      {String(t('gateaura.a2a_local_token_clear'))}
                    </button>
                  )}
                  <button
                    className="cron-btn text-sm"
                    disabled={a2aActionBusy}
                    onClick={() => setEditingToken((prev) => !prev)}
                  >
                    {String(t('gateaura.a2a_local_token_edit'))}
                  </button>
                </div>
              </div>
              {editingToken && (
                <div className="flex items-center gap-2 mt-2">
                  <input
                    type="password"
                    className="flex-1 min-w-0 px-2.5 py-1.5 text-sm border border-[var(--border2)] bg-[var(--md-surface-container)] text-[var(--text)] rounded"
                    placeholder={String(t('gateaura.a2a_local_token_placeholder'))}
                    value={tokenDraft}
                    onChange={(e) => setTokenDraft(e.target.value)}
                    autoComplete="off"
                  />
                  <button
                    className="cron-btn text-sm"
                    disabled={a2aActionBusy || !tokenDraft.trim()}
                    onClick={() => void handleSaveToken()}
                  >
                    {String(t('gateaura.a2a_local_token_save'))}
                  </button>
                </div>
              )}
              {tokenSaved && (
                <div
                  className="text-sm mt-1"
                  style={{ color: 'var(--md-success)' }}
                >
                  {String(t('gateaura.a2a_local_token_saved'))}
                </div>
              )}
              {tokenError && (
                <div
                  className="text-sm mt-1 break-words"
                  style={{ color: 'var(--md-error)' }}
                >
                  {tokenError}
                </div>
              )}
            </InfoCard>

            <InfoCard label={String(t('gateaura.probe_status'))}>
              <StatusChip tone={probeTone(probeState)} label={probeLabel} />
            </InfoCard>

            <InfoCard label={String(t('gateaura.last_checked'))}>
              <div className={VALUE_CLASS}>
                {formatIso(agent.probe.lastCheckedAt)}
              </div>
            </InfoCard>

            <InfoCard label={String(t('gateaura.consecutive_failures'))}>
              <div className={VALUE_CLASS}>
                {String(agent.probe.consecutiveFailures)}
              </div>
            </InfoCard>

            {agent.probe.lastError && (
              <InfoCard label={String(t('gateaura.last_error'))}>
                <div
                  className="text-base break-words"
                  style={{ color: 'var(--md-error)' }}
                >
                  {agent.probe.lastError}
                </div>
              </InfoCard>
            )}

            {agent.card && (
              <InfoCard label={String(t('gateaura.a2a_card_summary'))}>
                <div className={VALUE_CLASS}>
                  {agent.card.name || '—'}
                  {agent.card.version ? ` (${agent.card.version})` : ''}
                </div>
                {agent.card.description && (
                  <div className="text-sm text-[var(--muted)] mt-1">
                    {agent.card.description}
                  </div>
                )}
              </InfoCard>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
