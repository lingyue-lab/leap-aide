import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import CustomScrollbar from '@/components/common/CustomScrollbar';
import { Icon } from '@/components/common/Icons';
import LoadingSpinner from '@/components/common/LoadingSpinner';
import {
  probeLabelKey,
  probeTone,
  toneColor,
} from '@/components/gateaura/GateAuraBadges';
import { useGateAuraStore } from '@/stores/useGateAuraStore';
import type { GateAuraA2AAgent, GateAuraProbeState, GateAuraServer } from '@/types';

function A2AAgentProbeStatus({ agent }: { agent: GateAuraA2AAgent }) {
  const { t } = useTranslation('common');
  const state = (agent.probe.state || 'unknown') as GateAuraProbeState;
  const tone = probeTone(state);
  const color = toneColor(tone);
  const label = String(t(probeLabelKey(state), { defaultValue: agent.probe.state }));
  return (
    <span
      className="sidebar-item-dot-wrap"
      title={agent.probe.lastError || label}
      aria-label={label}
    >
      <span
        style={{
          width: 7,
          height: 7,
          borderRadius: '50%',
          background: color,
          flex: 'none',
        }}
      />
    </span>
  );
}

function ServerProbeStatus({ server }: { server: GateAuraServer }) {
  const { t } = useTranslation('common');
  const tone = probeTone(server.probe.state);
  const color = toneColor(tone);
  const label = String(
    t(probeLabelKey(server.probe.state), { defaultValue: server.probe.state }),
  );
  // Dot only — the label stays as tooltip/a11y text. The 24px wrapper is the
  // chat panel's dot geometry: its center lands on the same vertical axis as
  // the group count badge (item padding-right 16 + half the wrapper = 28px,
  // count badge padding-right 12 + half its 32px width = 28px).
  return (
    <span
      className="sidebar-item-dot-wrap"
      title={server.probe.lastError || label}
      aria-label={label}
    >
      <span
        style={{
          width: 7,
          height: 7,
          borderRadius: '50%',
          background: color,
          flex: 'none',
        }}
      />
    </span>
  );
}

/**
 * Sidebar target catalog only.
 *
 * Agent Bus overall status (the two URLs and the local gateway entry) lives
 * in the main-area overview; per-target probe health is the status column
 * here, next to each target.
 */
export default function GateAuraPanel() {
  const { t } = useTranslation('common');
  const servers = useGateAuraStore((s) => s.servers);
  const a2aAgents = useGateAuraStore((s) => s.a2aAgents);
  const sourceErrors = useGateAuraStore((s) => s.sourceErrors);
  const selectedServerId = useGateAuraStore((s) => s.selectedServerId);
  const selectedA2AAgentId = useGateAuraStore((s) => s.selectedA2AAgentId);
  const selectServer = useGateAuraStore((s) => s.selectServer);
  const selectA2AAgent = useGateAuraStore((s) => s.selectA2AAgent);
  const loading = useGateAuraStore((s) => s.loading);
  const refresh = useGateAuraStore((s) => s.refresh);

  const [expanded, setExpanded] = useState({ mcp: true, a2a: false });

  const sortedServers = useMemo(
    () => [...servers].sort((a, b) => a.id.localeCompare(b.id)),
    [servers],
  );
  const sortedA2AAgents = useMemo(
    () => [...a2aAgents].sort((a, b) => a.id.localeCompare(b.id)),
    [a2aAgents],
  );

  return (
    <div className="gateaura-panel flex flex-col flex-1 overflow-hidden">
      <div className="sidebar-header">
        <span className="sidebar-header-title">{t('tabs.gateaura')}</span>
        <div className="sidebar-header-actions">
          <button
            className="icon-btn"
            onClick={() => void refresh()}
            title={String(t('gateaura.refresh'))}
          >
            <Icon name="refresh" size={18} />
          </button>
        </div>
      </div>

      <CustomScrollbar className="flex-1">
        {loading && servers.length === 0 && (
          <div className="flex items-center justify-center py-6">
            <LoadingSpinner mode="inline" />
          </div>
        )}

        <div
          className={`sidebar-items-group-header${expanded.mcp ? '' : ' collapsed'}`}
          onClick={() => setExpanded((state) => ({ ...state, mcp: !state.mcp }))}
        >
          <Icon name="keyboard_arrow_down" size={14} className="sidebar-items-group-caret" />
          <span className="sidebar-items-group-label">MCP</span>
          <span className="sidebar-items-group-count">{servers.length}</span>
        </div>

        {expanded.mcp && sortedServers.map((server) => (
          <div
            key={server.id}
            className={`sidebar-item${selectedServerId === server.id ? ' active' : ''}`}
            onClick={() => selectServer(server.id)}
          >
            <div className="sidebar-item-text">
              <div className="sidebar-item-title-row">
                <span className="sidebar-item-title">{server.id}</span>
              </div>
              <div className="text-sm text-[var(--muted)] mt-0.5 truncate">
                {server.typeLabel}
              </div>
            </div>
            <ServerProbeStatus server={server} />
          </div>
        ))}

        {expanded.mcp && !loading && servers.length === 0 && (
          <div className="p-3 text-sm text-[var(--muted)] text-center italic">
            {String(t('gateaura.no_servers'))}
          </div>
        )}

        <div
          className={`sidebar-items-group-header${expanded.a2a ? '' : ' collapsed'}`}
          onClick={() => setExpanded((state) => ({ ...state, a2a: !state.a2a }))}
        >
          <Icon name="keyboard_arrow_down" size={14} className="sidebar-items-group-caret" />
          <span className="sidebar-items-group-label">
            {String(t('gateaura.a2a_agents'))}
          </span>
          <span className="sidebar-items-group-count">{sortedA2AAgents.length}</span>
        </div>

        {expanded.a2a && sortedA2AAgents.map((agent) => (
          <div
            key={agent.id}
            className={`sidebar-item${selectedA2AAgentId === agent.id ? ' active' : ''}`}
            onClick={() => selectA2AAgent(agent.id)}
          >
            <div className="sidebar-item-text">
              <div className="sidebar-item-title-row">
                <span className="sidebar-item-title">{agent.id}</span>
              </div>
              <div className="text-sm text-[var(--muted)] mt-0.5 truncate">
                {agent.description || agent.url}
              </div>
            </div>
            <A2AAgentProbeStatus agent={agent} />
          </div>
        ))}

        {expanded.a2a && !loading && sortedA2AAgents.length === 0 && (
          <div className="p-3 text-sm text-[var(--muted)] text-center italic">
            {sourceErrors?.a2aAgents === 'unsupported'
              ? String(t('gateaura.a2a_unsupported'))
              : String(t('gateaura.a2a_none'))}
          </div>
        )}
      </CustomScrollbar>
    </div>
  );
}
