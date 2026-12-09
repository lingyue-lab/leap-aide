import { useTranslation } from 'react-i18next';
import { Icon } from '@/components/common/Icons';
import { useGateAuraStore } from '@/stores/useGateAuraStore';

interface HealthFailure {
  key: string;
  title: string;
  url?: string;
  message: string;
}

/**
 * Failure details for the two Agent Bus URLs and the local gateway setup,
 * shown inside a target's detail view.
 *
 * The full Agent Bus status lives in GateAuraOverview (main area when no
 * target is selected); the sidebar carries only the target catalog.
 */
export default function GateAuraHealthNotice({
  className = '',
}: {
  className?: string;
}) {
  const { t } = useTranslation('common');
  const health = useGateAuraStore((s) => s.health);
  const gateway = useGateAuraStore((s) => s.gateway);
  const configured = useGateAuraStore((s) => s.configured);
  const sourceErrors = useGateAuraStore((s) => s.sourceErrors);

  const failures: HealthFailure[] = [];
  if (health.bus.state === 'failed') {
    failures.push({
      key: 'bus',
      title: String(t('gateaura.bus_endpoint')),
      url: health.bus.url,
      message: health.bus.message || String(t('gateaura.gateway_failed')),
    });
  }
  if (health.gateway.state === 'failed') {
    failures.push({
      key: 'gateway',
      title: String(t('gateaura.gateway_short')),
      url: health.gateway.url,
      message: health.gateway.message || String(t('gateaura.gateway_failed')),
    });
  }
  // The panel already carries a dedicated "not configured" hint; only
  // surface catalog API errors here once the integration is set up.
  if (configured && health.bus.state !== 'failed' && sourceErrors.targets) {
    failures.push({
      key: 'catalog',
      title: String(t('gateaura.bus_endpoint')),
      message: String(
        t(`gateaura.errors.${sourceErrors.targets}`, {
          defaultValue: sourceErrors.targets,
        }),
      ),
    });
  }
  if (gateway.state === 'failed') {
    failures.push({
      key: 'setup',
      title: String(t('gateaura.gateway_setup')),
      message: gateway.message || String(t('gateaura.unknown_error')),
    });
  }

  if (failures.length === 0) return null;

  return (
    <div
      className={`p-4 border border-[var(--border2)] flex flex-col gap-3 ${className}`.trim()}
      style={{
        borderRadius: 'var(--md-shape-md)',
        background: 'var(--md-surface-container-low)',
      }}
    >
      {failures.map((failure) => (
        <div key={failure.key}>
          <div
            className="flex items-center gap-2 text-base font-medium"
            style={{ color: 'var(--md-error)' }}
          >
            <Icon name="warning" size={16} />
            <span>{failure.title}</span>
          </div>
          {failure.url && (
            <div className="text-sm text-[var(--muted)] break-all font-mono mt-0.5">
              {failure.url}
            </div>
          )}
          <div className="text-sm text-[var(--text)] break-words mt-0.5">
            {failure.message}
          </div>
        </div>
      ))}
    </div>
  );
}
