import { useTranslation } from 'react-i18next';
import { Icon } from '@/components/common/Icons';
import {
  StatusChip,
  type GateAuraTone,
  toneColor,
} from '@/components/gateaura/GateAuraBadges';
import { InfoCard } from '@/components/gateaura/GateAuraCards';
import { useGateAuraStore } from '@/stores/useGateAuraStore';
import type { GateAuraUrlHealth } from '@/types';

function formatIso(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function urlTone(health: GateAuraUrlHealth): GateAuraTone {
  if (health.state === 'ok') return 'success';
  if (health.state === 'failed') return 'error';
  return 'neutral';
}

function UrlCard({
  label,
  health,
}: {
  label: string;
  health: GateAuraUrlHealth;
}) {
  const { t } = useTranslation('common');
  const color = toneColor(urlTone(health));
  const stateLabel = String(
    t(`gateaura.health_states.${health.state}`, {
      defaultValue: health.state,
    }),
  );
  return (
    <InfoCard label={label}>
      <div className="text-base text-[var(--text)] font-mono break-all">
        {health.url || '—'}
      </div>
      <div className="flex items-center gap-3 flex-wrap mt-1">
        <span className="flex items-center gap-1.5 text-sm" style={{ color }}>
          <span
            style={{
              width: 8,
              height: 8,
              borderRadius: '50%',
              background: color,
              flex: 'none',
            }}
          />
          {stateLabel}
        </span>
        <span className="text-sm text-[var(--muted)]">
          {t('gateaura.last_checked')}: {formatIso(health.checkedAt)}
        </span>
      </div>
      {health.state === 'failed' && health.message && (
        <div
          className="text-sm mt-1 break-words"
          style={{ color: 'var(--md-error)' }}
        >
          {health.message}
        </div>
      )}
    </InfoCard>
  );
}

/**
 * Main-area overview of the Agent Bus integration.
 *
 * The sidebar carries only the MCP target catalog; every Agent-Bus-wide
 * status (the two configured URLs, the local gateway entry, and catalog
 * errors) lives here, styled like the Workspaces and Tasks main views.
 */
export default function GateAuraOverview() {
  const { t } = useTranslation('common');
  const health = useGateAuraStore((s) => s.health);
  const gateway = useGateAuraStore((s) => s.gateway);
  const configured = useGateAuraStore((s) => s.configured);
  const baseUrl = useGateAuraStore((s) => s.baseUrl);
  const profile = useGateAuraStore((s) => s.profile);
  const sourceErrors = useGateAuraStore((s) => s.sourceErrors);
  const a2aInbound = useGateAuraStore((s) => s.a2aInbound);
  const a2aActionBusy = useGateAuraStore((s) => s.a2aActionBusy);
  const a2aActionError = useGateAuraStore((s) => s.a2aActionError);
  const registerA2A = useGateAuraStore((s) => s.registerA2A);
  const unregisterA2A = useGateAuraStore((s) => s.unregisterA2A);
  const refresh = useGateAuraStore((s) => s.refresh);

  const a2aRegTone: GateAuraTone =
    a2aInbound.registrationState === 'registered'
      ? 'success'
      : a2aInbound.registrationState === 'failed'
        ? 'error'
        : a2aInbound.registrationState === 'disabled'
          ? 'warn'
          : 'neutral';
  const a2aRegLabel = String(
    t(`gateaura.a2a_reg_states.${a2aInbound.registrationState}`, {
      defaultValue: a2aInbound.registrationState,
    }),
  );

  const failed =
    health.bus.state === 'failed' || health.gateway.state === 'failed';
  const healthy =
    health.bus.state === 'ok' && health.gateway.state === 'ok';

  let tone: GateAuraTone = 'neutral';
  let statusLabel = '';
  if (!gateway.configured) {
    tone = 'warn';
    statusLabel = String(t('gateaura.gateway_not_configured'));
  } else if (failed) {
    tone = 'error';
    statusLabel = String(t('gateaura.gateway_failed'));
  } else if (healthy) {
    tone = 'success';
    statusLabel = String(t('gateaura.gateway_connected'));
  } else {
    tone = 'neutral';
    statusLabel = String(t('gateaura.gateway_connecting'));
  }

  const showRetry =
    gateway.configured &&
    (failed || gateway.state === 'failed' || !gateway.installed);
  const ensureLabel = String(
    t(`gateaura.gateway_states.${gateway.state}`, {
      defaultValue: gateway.state,
    }),
  );
  const catalogError =
    configured && sourceErrors.targets
      ? String(
          t(`gateaura.errors.${sourceErrors.targets}`, {
            defaultValue: sourceErrors.targets,
          }),
        )
      : '';

  return (
    <div className="task-detail flex-1 flex flex-col overflow-hidden h-full">
      <div className="topbar">
        <div className="flex-1 min-w-0 overflow-hidden">
          <div className="topbar-title">
            {String(t('gateaura.gateway_title'))}
          </div>
          <div className="topbar-meta">{baseUrl || '—'}</div>
        </div>
        <div className="topbar-chips">
          {showRetry ? (
            <button
              className="cron-btn text-sm"
              onClick={() => void refresh()}
            >
              {String(t('gateaura.retry'))}
            </button>
          ) : (
            <button
              className="icon-btn"
              onClick={() => void refresh()}
              title={String(t('gateaura.refresh'))}
            >
              <Icon name="refresh" size={18} />
            </button>
          )}
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-4">
        <div style={{ maxWidth: 672, marginLeft: 'auto', marginRight: 'auto' }}>
          <div className="grid gap-3">
            <InfoCard label={String(t('gateaura.overall_status'))}>
              <StatusChip tone={tone} label={statusLabel} />
              {!configured && (
                <div className="text-sm text-[var(--muted)] mt-1">
                  {String(t('gateaura.not_configured'))}
                </div>
              )}
              {catalogError && (
                <div
                  className="text-sm mt-1 break-words"
                  style={{ color: 'var(--md-error)' }}
                >
                  {catalogError}
                </div>
              )}
            </InfoCard>

            <UrlCard
              label={String(t('gateaura.bus_endpoint'))}
              health={health.bus}
            />
            <UrlCard
              label={String(t('gateaura.gateway_short'))}
              health={health.gateway}
            />

            <InfoCard label={String(t('gateaura.gateway_entry'))}>
              <div className="text-base text-[var(--text)]">
                {gateway.installed
                  ? String(t('gateaura.already_installed'))
                  : String(t('gateaura.not_installed'))}
              </div>
              <div className="text-sm text-[var(--muted)] mt-0.5">
                {t('gateaura.profile_label', { profile: profile ?? '—' })}
                <span className="mx-2">·</span>
                <span
                  style={{
                    color:
                      gateway.state === 'failed'
                        ? 'var(--md-error)'
                        : undefined,
                  }}
                >
                  {ensureLabel}
                </span>
              </div>
              {gateway.state === 'failed' && gateway.message && (
                <div
                  className="text-sm mt-1 break-words"
                  style={{ color: 'var(--md-error)' }}
                >
                  {gateway.message}
                </div>
              )}
            </InfoCard>

            <InfoCard label={String(t('gateaura.a2a_inbound_title'))}>
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <StatusChip tone={a2aRegTone} label={a2aRegLabel} />
                <div className="flex items-center gap-2">
                  <button
                    className="cron-btn text-sm"
                    disabled={a2aActionBusy || !a2aInbound.enabled}
                    onClick={() => void registerA2A()}
                  >
                    {String(t('gateaura.a2a_register'))}
                  </button>
                  <button
                    className="cron-btn text-sm"
                    disabled={a2aActionBusy}
                    onClick={() => void unregisterA2A()}
                  >
                    {String(t('gateaura.a2a_unregister'))}
                  </button>
                </div>
              </div>
              <div className="text-sm text-[var(--muted)] mt-2 flex flex-wrap gap-x-3 gap-y-1">
                <span>
                  {a2aInbound.enabled
                    ? String(t('gateaura.a2a_enabled'))
                    : String(t('gateaura.a2a_disabled'))}
                </span>
                <span>
                  {String(t('gateaura.a2a_auto_register_label'))}:{' '}
                  {a2aInbound.autoRegister ? 'on' : 'off'}
                </span>
                <span>
                  {String(t('gateaura.a2a_port_label'))}: {a2aInbound.port}
                </span>
                {a2aInbound.agentName && (
                  <span className="font-mono">{a2aInbound.agentName}</span>
                )}
              </div>
              <div className="text-base text-[var(--text)] font-mono break-all mt-1">
                {a2aInbound.publicUrl || '—'}
              </div>
              <div className="text-sm text-[var(--muted)] mt-1">
                {String(t('gateaura.a2a_card_status'))}:{' '}
                {String(
                  t(`gateaura.health_states.${a2aInbound.cardState}`, {
                    defaultValue: a2aInbound.cardState,
                  }),
                )}
                {a2aInbound.checkedAt && (
                  <>
                    <span className="mx-2">·</span>
                    {String(t('gateaura.last_checked'))}:{' '}
                    {formatIso(a2aInbound.checkedAt)}
                  </>
                )}
              </div>
              {(a2aInbound.errorMessage || a2aActionError) && (
                <div
                  className="text-sm mt-1 break-words"
                  style={{ color: 'var(--md-error)' }}
                >
                  {a2aActionError || a2aInbound.errorMessage}
                </div>
              )}
            </InfoCard>
          </div>
        </div>
      </div>
    </div>
  );
}
