import { describe, it, expect } from 'vitest';
import { render } from '@testing-library/react';
import CollapseCard from '@/components/chat/CollapseCard';
import LiveTokenCount, { formatLiveTokens } from '@/components/chat/LiveTokenCount';

describe('LiveTokenCount — formatting', () => {
  it('formats small counts with the ≈ prefix', () => {
    expect(formatLiveTokens(42)).toBe('≈42');
  });

  it('formats thousand-scale counts as K, matching CompressionCard', () => {
    expect(formatLiveTokens(1234)).toBe('≈1K');
    expect(formatLiveTokens(1500)).toBe('≈2K');
  });
});

describe('CollapseCard — trailing slot', () => {
  it('renders trailing content immediately before the chevron', () => {
    const { container } = render(
      <CollapseCard title="reasoning" trailing={<span className="live-token-count">≈42</span>} />,
    );
    const header = container.querySelector('.collapse-card-header')!;
    const children = Array.from(header.children);
    const trailingIdx = children.findIndex((el) => el.classList.contains('live-token-count'));
    const chevronIdx = children.findIndex((el) => el.classList.contains('collapse-card-chevron'));
    expect(trailingIdx).toBeGreaterThanOrEqual(0);
    expect(chevronIdx).toBeGreaterThanOrEqual(0);
    expect(trailingIdx).toBeLessThan(chevronIdx);
  });

  it('renders no trailing node when the prop is absent', () => {
    const { container } = render(<CollapseCard title="reasoning" />);
    const header = container.querySelector('.collapse-card-header')!;
    expect(header.querySelector('.live-token-count')).toBeNull();
    // The original DOM shape is unchanged: title, spacer, chevron.
    expect(Array.from(header.children).map((el) => el.className)).toEqual([
      'collapse-card-title',
      'collapse-card-spacer',
      'icon-wrap collapse-card-chevron',
    ]);
  });
});

describe('LiveTokenCount — rendering', () => {
  it('renders the ≈ count with a tooltip explaining it is an estimate', () => {
    const { container } = render(<LiveTokenCount tokens={42} />);
    const el = container.querySelector('.live-token-count')!;
    expect(el.textContent).toBe('≈42');
    expect(el.getAttribute('title')).toBeTruthy();
    expect(el.getAttribute('title')).toMatch(/estimat/i);
  });
});
