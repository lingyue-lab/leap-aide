import { useTranslation } from 'react-i18next';

/**
 * Format a live token count as an exact integer plus its unit: `42 toks`,
 * `1234 toks`. No thousands abbreviation — the number is small enough that
 * rounding to `1K` would lose the movement the label exists to show.
 */
export function formatLiveTokens(n: number): string {
  const value = Math.max(0, Math.round(n));
  return `${value} tok${value === 1 ? '' : 's'}`;
}

/**
 * Live token count shown on the collapse-card header of the message that is
 * currently being generated. The number is counted in the browser from the
 * text as it arrives, so it moves in step with what the user can see; the
 * tooltip says it is an approximation rather than the provider's exact usage.
 */
export default function LiveTokenCount({ tokens }: { tokens: number }) {
  const { t } = useTranslation();
  return (
    <span className="live-token-count" title={t('chat:liveTokens.tooltip')}>
      {formatLiveTokens(tokens)}
    </span>
  );
}
