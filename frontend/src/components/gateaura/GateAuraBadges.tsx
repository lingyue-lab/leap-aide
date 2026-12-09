import type { GateAuraProbeState } from '@/types';

export type GateAuraTone = 'success' | 'error' | 'warn' | 'neutral';

export function toneColor(tone: GateAuraTone): string {
  switch (tone) {
    case 'success':
      return 'var(--md-success)';
    case 'error':
      return 'var(--md-error)';
    case 'warn':
      return 'var(--md-warn)';
    default:
      return 'var(--md-outline)';
  }
}

export function probeTone(state: GateAuraProbeState): GateAuraTone {
  switch (state) {
    case 'healthy':
      return 'success';
    case 'unhealthy':
      return 'error';
    case 'unprobeable':
      return 'warn';
    default:
      return 'neutral';
  }
}

export function probeLabelKey(state: GateAuraProbeState): string {
  return `gateaura.probe_states.${state}`;
}

/** M3 assist chip with a status dot. */
export function StatusChip({
  tone,
  label,
}: {
  tone: GateAuraTone;
  label: string;
}) {
  const color = toneColor(tone);
  return (
    <span
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 6,
        fontSize: 14,
        fontWeight: 500,
        lineHeight: 1.4,
        color,
        border: `1px solid ${color}`,
        borderRadius: 'var(--md-shape-full)',
        padding: '1px 10px',
        whiteSpace: 'nowrap',
      }}
    >
      <span
        style={{
          width: 8,
          height: 8,
          borderRadius: '50%',
          background: color,
          flex: 'none',
        }}
      />
      {label}
    </span>
  );
}
