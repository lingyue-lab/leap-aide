import type { ReactNode } from 'react';

/* M3 shape token for cards — mirrors WorkspaceOverview. */
export const SHAPE_MD = 'var(--md-shape-md)';

/**
 * Labelled info card shared by the Agent Bus main-area views.
 *
 * Mirrors the card pattern used by WorkspaceOverview and TaskDetail so the
 * Agent Bus overview and target detail stay visually identical.
 */
export function InfoCard({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <div
      className="p-4 border border-[var(--border2)]"
      style={{
        borderRadius: SHAPE_MD,
        background: 'var(--md-surface-container-low)',
      }}
    >
      <div className="text-base font-medium text-[var(--muted)] mb-0.5">
        {label}
      </div>
      {children}
    </div>
  );
}
