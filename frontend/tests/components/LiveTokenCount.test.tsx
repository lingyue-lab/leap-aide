import { describe, it, expect } from 'vitest';
import { render } from '@testing-library/react';
import CollapseCard from '@/components/chat/CollapseCard';
import LiveTokenCount, { formatLiveTokens } from '@/components/chat/LiveTokenCount';
import MessageRow from '@/components/chat/MessageRow';
import ChatMessages from '@/components/chat/ChatMessages';
import type { Message } from '@/types';

describe('LiveTokenCount — formatting', () => {
  it('formats a count as an exact integer plus its unit', () => {
    expect(formatLiveTokens(42)).toBe('42 toks');
    expect(formatLiveTokens(1)).toBe('1 tok');
  });

  it('never abbreviates thousands, so the number keeps moving', () => {
    expect(formatLiveTokens(1234)).toBe('1234 toks');
    expect(formatLiveTokens(1500)).toBe('1500 toks');
  });
});

describe('CollapseCard — trailing slot', () => {
  it('renders trailing content immediately before the chevron', () => {
    const { container } = render(
      <CollapseCard title="reasoning" trailing={<span className="live-token-count">42 toks</span>} />,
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
  it('renders the count with a tooltip explaining it is approximate', () => {
    const { container } = render(<LiveTokenCount tokens={42} />);
    const el = container.querySelector('.live-token-count')!;
    expect(el.textContent).toBe('42 toks');
    expect(el.getAttribute('title')).toBeTruthy();
    expect(el.getAttribute('title')).toMatch(/approximat/i);
  });
});

describe('MessageRow — live token count on the reasoning card', () => {
  it('shows the count on the reasoning card when the message is the current one', () => {
    const msg: Message = {
      role: 'assistant',
      content: '<think>reasoning trace</think>',
      _live: true,
      _live_tokens: 42,
    };
    const { container } = render(
      <MessageRow
        message={msg}
        messages={[msg]}
        toolCalls={[]}
        thinkingText="reasoning trace"
        isCurrentMessage
        streaming
      />,
    );
    expect(container.querySelector('.live-token-count')?.textContent).toBe('42 toks');
  });

  it('hides the count when the message is not the current one', () => {
    const msg: Message = {
      role: 'assistant',
      content: '<think>reasoning trace</think>',
      _live: true,
      _live_tokens: 42,
    };
    const { container } = render(
      <MessageRow message={msg} messages={[msg]} toolCalls={[]} thinkingText="reasoning trace" streaming />,
    );
    expect(container.querySelector('.live-token-count')).toBeNull();
  });

  it('hides the count when the stream is not active', () => {
    const msg: Message = {
      role: 'assistant',
      content: '<think>reasoning trace</think>',
      _live: true,
      _live_tokens: 42,
    };
    const { container } = render(
      <MessageRow
        message={msg}
        messages={[msg]}
        toolCalls={[]}
        thinkingText="reasoning trace"
        isCurrentMessage
        streaming={false}
      />,
    );
    expect(container.querySelector('.live-token-count')).toBeNull();
  });
});

describe('ChatMessages — live token count rendering', () => {
  it('shows the count on exactly one card even if several rows carry one', () => {
    const messages: Message[] = [
      { role: 'assistant', content: '<think>older reasoning</think>', _live: true, _live_tokens: 10 },
      { role: 'tool', content: '', tool_call_id: 't1', tool_name: 'bash', _live: true, _live_tokens: 42 },
    ];
    const { container } = render(<ChatMessages messages={messages} streaming />);
    const badges = container.querySelectorAll('.live-token-count');
    // Exactly one — `<= 1` would also pass on zero, which is precisely the
    // state the C1/C2 defects produced (no badge at all).
    expect(badges.length).toBe(1);
    expect(badges[0].textContent).toBe('42 toks');
    // The in-flight (last) row owns it, not the stale assistant row above.
    expect(container.querySelectorAll('[data-msg-idx="0"] .live-token-count')).toHaveLength(0);
    const owner = badges[0].closest('.msg-row');
    expect(owner?.classList.contains('tool-message')).toBe(true);
    expect(container.querySelector('[data-msg-idx="1"] .live-token-count')).toBe(badges[0]);
  });

  it('shows the count on the tool card while the tool is running', () => {
    const messages: Message[] = [
      { role: 'assistant', content: 'body text', _live: true },
      { role: 'tool', content: '', tool_call_id: 't1', tool_name: 'bash', _live: true, _live_tokens: 42 },
    ];
    const { container } = render(<ChatMessages messages={messages} streaming />);
    const badges = container.querySelectorAll('.live-token-count');
    expect(badges.length).toBe(1);
    expect(badges[0].textContent).toBe('42 toks');
  });

  it('shows no count at all once the stream is over', () => {
    const messages: Message[] = [
      { role: 'assistant', content: '<think>reasoning trace</think>', _live: true, _live_tokens: 42 },
    ];
    const { container } = render(<ChatMessages messages={messages} streaming={false} />);
    expect(container.querySelector('.live-token-count')).toBeNull();
  });

  it('shows the count on the reasoning card of a reasoning-only turn', () => {
    // ChatMessages derives thinkingText itself via extractThinkingText, so the
    // fixture is a real <think> body — not a thinkingText prop — which is the
    // shape the backend produces while the model is still reasoning.
    const messages: Message[] = [
      { role: 'assistant', content: '<think>reasoning trace</think>', _live: true, _live_tokens: 42 },
    ];
    const { container } = render(<ChatMessages messages={messages} streaming />);
    const badges = container.querySelectorAll('.live-token-count');
    expect(badges.length).toBe(1);
    expect(badges[0].textContent).toBe('42 toks');
    expect(badges[0].closest('.collapse-card--reasoning')).not.toBeNull();
  });

  it('shows no count on a plain assistant text message', () => {
    const messages: Message[] = [
      { role: 'assistant', content: 'plain answer', _live: true, _live_tokens: 42 },
    ];
    const { container } = render(<ChatMessages messages={messages} streaming />);
    expect(container.querySelector('.live-token-count')).toBeNull();
  });
});
