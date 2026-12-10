import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronRightIcon, Icon } from '@/components/common/Icons';
import LoadingSpinner from '@/components/common/LoadingSpinner';
import {
  StatusChip,
  probeLabelKey,
  probeTone,
} from '@/components/gateaura/GateAuraBadges';
import { InfoCard, SHAPE_MD } from '@/components/gateaura/GateAuraCards';
import GateAuraHealthNotice from '@/components/gateaura/GateAuraHealthNotice';
import { useGateAuraStore } from '@/stores/useGateAuraStore';

function formatIso(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
}

function formatUnix(value: number): string {
  if (!value) return '—';
  const date = new Date(value * 1000);
  if (Number.isNaN(date.getTime())) return '—';
  return date.toLocaleString();
}

const VALUE_CLASS = 'text-base text-[var(--text)] break-words';

export default function GateAuraDetail() {
  const { t } = useTranslation('common');
  const servers = useGateAuraStore((s) => s.servers);
  const selectedServerId = useGateAuraStore((s) => s.selectedServerId);
  const gateway = useGateAuraStore((s) => s.gateway);
  const toolCalls = useGateAuraStore((s) => s.toolCalls);
  const toolCallsLoading = useGateAuraStore((s) => s.toolCallsLoading);
  const toolCallsError = useGateAuraStore((s) => s.toolCallsError);
  const loadToolCalls = useGateAuraStore((s) => s.loadToolCalls);
  const clearSelection = useGateAuraStore((s) => s.clearSelection);

  const server = servers.find((item) => item.id === selectedServerId) ?? null;

  const [expandedCalls, setExpandedCalls] = useState<Set<number>>(new Set());

  useEffect(() => {
    if (server && gateway.installed) {
      void loadToolCalls(server.id);
    }
  }, [server?.id, gateway.installed, loadToolCalls]);

  useEffect(() => {
    setExpandedCalls(new Set());
  }, [server?.id]);

  if (!server) return null;

  const probeLabel = String(
    t(probeLabelKey(server.probe.state), { defaultValue: server.probe.state }),
  );
  const calls = toolCalls[server.id] ?? [];

  const toggleCall = (callId: number) => {
    setExpandedCalls((previous) => {
      const next = new Set(previous);
      if (next.has(callId)) next.delete(callId);
      else next.add(callId);
      return next;
    });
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
          <div className="topbar-title">{server.id}</div>
          <div className="topbar-meta">{server.typeLabel}</div>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-4">
        <div style={{ maxWidth: 672, marginLeft: 'auto', marginRight: 'auto' }}>
          <GateAuraHealthNotice className="mb-4" />

          <div className="grid gap-3">
            <InfoCard label={String(t('gateaura.name'))}>
              <div className={VALUE_CLASS}>{server.id}</div>
            </InfoCard>

            <InfoCard label={String(t('gateaura.type'))}>
              <div className={VALUE_CLASS}>{server.typeLabel}</div>
            </InfoCard>

            <InfoCard label={String(t('gateaura.upstream_endpoint'))}>
              <div className="text-base text-[var(--text)] font-mono break-all">
                {server.endpoint || '—'}
              </div>
            </InfoCard>

            <InfoCard label={String(t('gateaura.gateway_endpoint'))}>
              <div className="text-base text-[var(--text)] font-mono break-all">
                {gateway.url || '—'}
              </div>
              {gateway.host && (
                <div className="text-sm text-[var(--muted)] mt-0.5">
                  Host: {gateway.host}
                </div>
              )}
            </InfoCard>

            <InfoCard label={String(t('gateaura.probe_status'))}>
              <StatusChip
                tone={probeTone(server.probe.state)}
                label={probeLabel}
              />
            </InfoCard>

            <InfoCard label={String(t('gateaura.protocol_era'))}>
              <div className={VALUE_CLASS}>{server.probe.protocolEra || '—'}</div>
            </InfoCard>

            <InfoCard label={String(t('gateaura.last_checked'))}>
              <div className={VALUE_CLASS}>
                {formatIso(server.probe.lastCheckedAt)}
              </div>
            </InfoCard>

            <InfoCard label={String(t('gateaura.consecutive_failures'))}>
              <div className={VALUE_CLASS}>
                {String(server.probe.consecutiveFailures)}
              </div>
            </InfoCard>

            {server.probe.lastError && (
              <InfoCard label={String(t('gateaura.last_error'))}>
                <div
                  className="text-base break-words"
                  style={{ color: 'var(--md-error)' }}
                >
                  {server.probe.lastError}
                </div>
              </InfoCard>
            )}

            {server.probe.reason && (
              <InfoCard label={String(t('gateaura.reason'))}>
                <div className={VALUE_CLASS}>{server.probe.reason}</div>
              </InfoCard>
            )}
          </div>

          <div className="mt-5">
            <div className="flex items-center justify-between gap-2 mb-2">
              <div className="text-base font-medium text-[var(--muted)]">
                {String(t('gateaura.recent_tool_calls'))}
              </div>
              {gateway.installed && (
                <button
                  className="icon-btn"
                  onClick={() => void loadToolCalls(server.id, true)}
                  title={String(t('gateaura.refresh'))}
                >
                  <Icon name="refresh" size={16} />
                </button>
              )}
            </div>

            {!gateway.installed ? (
              <div className="text-sm text-[var(--muted)] text-center py-4 italic">
                {String(t('gateaura.gateway_tool_calls_hint'))}
              </div>
            ) : toolCallsLoading && calls.length === 0 ? (
              <div className="flex items-center justify-center py-4">
                <LoadingSpinner mode="inline" />
              </div>
            ) : toolCallsError ? (
              <div className="text-sm text-[var(--accent)] py-2">
                {toolCallsError}
              </div>
            ) : calls.length === 0 ? (
              <div className="text-sm text-[var(--muted)] text-center py-4 italic">
                {String(t('gateaura.no_tool_calls'))}
              </div>
            ) : (
              calls.map((call) => {
                const isExpanded = expandedCalls.has(call.id);
                return (
                  <div
                    key={`${call.id}-${call.toolName}`}
                    className="mb-2 border border-[var(--border2)] overflow-hidden"
                    style={{ borderRadius: SHAPE_MD }}
                  >
                    <button
                      className="w-full flex items-center justify-between px-3 text-left transition-colors"
                      style={{
                        minHeight: 48,
                        borderRadius: SHAPE_MD,
                        background: 'var(--md-surface-container-low)',
                      }}
                      onMouseEnter={(e) => {
                        e.currentTarget.style.background = 'var(--md-state-hover)';
                      }}
                      onMouseLeave={(e) => {
                        e.currentTarget.style.background = 'var(--md-surface-container-low)';
                      }}
                      onClick={() => toggleCall(call.id)}
                    >
                      <div className="flex-1 min-w-0 flex items-center gap-2">
                        <span className="text-sm text-[var(--muted)] font-mono shrink-0">
                          {call.toolName}
                        </span>
                        <span className="text-base text-[var(--text)] truncate">
                          {call.preview || '—'}
                        </span>
                      </div>
                      <div className="flex items-center gap-2 shrink-0 ml-2">
                        <span className="text-sm text-[var(--muted)] whitespace-nowrap">
                          {formatUnix(call.ts)}
                        </span>
                        <ChevronRightIcon
                          size={18}
                          className={`text-[var(--muted)] transition-transform duration-200 shrink-0 ${isExpanded ? 'rotate-90' : ''}`}
                        />
                      </div>
                    </button>
                    <div
                      style={{
                        display: 'grid',
                        gridTemplateRows: isExpanded ? '1fr' : '0fr',
                        transition: 'grid-template-rows 0.2s ease',
                      }}
                    >
                      <div style={{ overflow: 'hidden' }}>
                        <div
                          className="border-t border-[var(--border2)]"
                          style={{ background: 'var(--md-surface-container)' }}
                        >
                          <div className="px-4 pt-3 pb-2 border-b border-[var(--border2)] text-base font-medium text-[var(--muted)]">
                            {String(t('gateaura.tool_input'))}
                          </div>
                          <pre
                            className="px-4 pb-3 text-sm text-[var(--text)]"
                            style={{
                              margin: 0,
                              whiteSpace: 'pre-wrap',
                              wordBreak: 'break-word',
                              fontFamily: 'monospace',
                              maxHeight: 240,
                              overflow: 'auto',
                            }}
                          >
                            {call.input || '—'}
                          </pre>
                          <div className="px-4 pt-3 pb-2 border-t border-b border-[var(--border2)] text-base font-medium text-[var(--muted)]">
                            {String(t('gateaura.tool_output'))}
                          </div>
                          <pre
                            className="px-4 pb-3 text-sm text-[var(--text)]"
                            style={{
                              margin: 0,
                              whiteSpace: 'pre-wrap',
                              wordBreak: 'break-word',
                              fontFamily: 'monospace',
                              maxHeight: 240,
                              overflow: 'auto',
                            }}
                          >
                            {call.content || call.preview || '—'}
                          </pre>
                        </div>
                      </div>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
