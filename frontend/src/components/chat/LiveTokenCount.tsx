import { useTranslation } from 'react-i18next';

/**
 * Format an estimated token count the same way the repo already formats
 * approximate token counts (CompressionCard.fmtTokens): ≈N below 1000, ≈NK
 * at or above 1000. The ≈ prefix is what marks the number as an estimate
 * rather than the provider's exact usage.
 */
export function formatLiveTokens(n: number): string {
  if (n >= 1000) return `≈${Math.round(n / 1000)}K`;
  return `≈${n}`;
}

/**
 * Live estimated output-token count shown on the collapse-card header of
 * the message that is currently being generated.
 */
export default function LiveTokenCount({ tokens }: { tokens: number }) {
  const { t } = useTranslation();
  return (
    <span className="live-token-count" title={t('chat:liveTokens.tooltip')}>
      {formatLiveTokens(tokens)}
    </span>
  );
}
