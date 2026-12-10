/**
 * The session actions dropdown gains "Stop everything now", and every stop
 * control must state its scope in its tooltip (issue #121 rework).
 *
 * Without visible scope labels, pressing Stop still reads as "stop this
 * whole session" and issue #121 comes back as a reopened bug. The three
 * operations are orthogonal:
 *   - Stop (composer)       → main turn only; subagents keep running,
 *   - sidebar abort button  → that one subagent only (must stay unchanged),
 *   - stop-all (dropdown)   → this turn and every running subagent.
 *
 * The real locale files are loaded (via @/i18n/config) so both the English
 * and the zh-CN copy are asserted from the shipped resources.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, fireEvent, screen } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import SessionItem from '@/components/sidebar/SessionItem';
import { useSessionStore } from '@/stores/useSessionStore';
import i18n from '@/i18n/config';
import type { SessionListItem, DelegateChildSession } from '@/types';

// useSessionStreaming reads notify/WebSocket state that does not exist in
// jsdom; stub it so SessionItem's import chain resolves without crashing.
vi.mock('@/hooks/useSessionStreaming', () => ({
  useSessionStreaming: () => false,
}));

const fakeSession = (overrides: Partial<SessionListItem> = {}): SessionListItem => ({
  session_id: 's1',
  title: 'normal title',
  created_at: 0,
  ...overrides,
} as SessionListItem);

const fakeChild = (overrides: Partial<DelegateChildSession> = {}): DelegateChildSession => ({
  id: 'child-1',
  title: 'Subagent Task',
  started_at: 0,
  ...overrides,
} as DelegateChildSession);

beforeEach(() => {
  useSessionStore.setState({
    sessions: [],
    currentSessionId: null,
    currentSession: null,
  });
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

afterEach(async () => {
  await i18n.changeLanguage('en');
});

const renderSession = (session: SessionListItem = fakeSession()) =>
  render(<SessionItem session={session} isActive={false} onClick={() => {}} />);

/**
 * Render with the main turn streaming so the stop-everything gate is open.
 * The turn-running state is signalled by active_stream_id on a background
 * session (SessionItem line: isActive ? chatActiveStreamId : active_stream_id).
 */
const renderStreamingSession = () =>
  renderSession(fakeSession({ active_stream_id: 'stream-1' }));

/** Open the sidebar-item-actions-trigger dropdown. */
const openMenu = () => {
  const trigger = document.querySelector('.sidebar-item-actions-trigger') as HTMLElement;
  fireEvent.click(trigger);
};

/** The dropdown row that carries the given label text. */
const menuOpt = (label: string) => screen.getByText(label).closest('button') as HTMLButtonElement;

describe('SessionItem — stop-everything dropdown action', () => {
  it('shows the stop-everything item with its scope tooltip (en)', () => {
    renderStreamingSession();
    openMenu();

    const item = menuOpt('Stop everything now');
    expect(item).toHaveClass('sidebar-item-action-opt');
    expect(item).toHaveAttribute(
      'title',
      'Stop this turn and every running subagent',
    );
  });

  it('shows the stop-everything item with its scope tooltip (zh-CN)', async () => {
    await i18n.changeLanguage('zh-CN');
    renderStreamingSession();
    openMenu();

    const item = menuOpt('立刻停止所有');
    expect(item).toHaveClass('sidebar-item-action-opt');
    expect(item).toHaveAttribute(
      'title',
      '停止当前回合及所有正在运行的子代理',
    );
  });

  it('posts to the session stop-all endpoint and closes the menu', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      // main: false is a normal outcome (main already ended) — the UI must
      // not treat it as a failure.
      json: async () => ({ ok: true, main: false, children: 2 }),
    });
    vi.stubGlobal('fetch', fetchMock);

    renderStreamingSession();
    openMenu();
    fireEvent.click(screen.getByText('Stop everything now'));

    await vi.waitFor(() => {
      expect(fetchMock).toHaveBeenCalled();
    });
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toContain('/api/sessions/s1/stop-all');
    expect(init?.method).toBe('POST');
    expect(init?.credentials).toBe('include');
    // The menu closes after the action is triggered.
    expect(screen.queryByText('Stop everything now')).toBeNull();
  });

  it('ignores a failed stop-all silently — no dialog, no crash', async () => {
    const fetchMock = vi.fn().mockRejectedValue(new Error('network down'));
    vi.stubGlobal('fetch', fetchMock);
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {});
    const confirmSpy = vi.spyOn(window, 'confirm').mockImplementation(() => false);

    renderStreamingSession();
    openMenu();
    fireEvent.click(screen.getByText('Stop everything now'));

    // The click handler must swallow the rejection (an escaped one fails
    // the run as an unhandled rejection) and show no error UI.
    await vi.waitFor(() => {
      expect(fetchMock).toHaveBeenCalled();
    });
    await vi.waitFor(() => {
      expect(screen.queryByText('Stop everything now')).toBeNull();
    });
    expect(alertSpy).not.toHaveBeenCalled();
    expect(confirmSpy).not.toHaveBeenCalled();
  });

  it('keeps the per-subagent abort button tooltip unchanged (en)', () => {
    render(
      <SessionItem
        session={fakeSession({ _has_delegate_children: true, _delegate_children_count: 1 })}
        isActive={false}
        onClick={() => {}}
        delegateChildren={[fakeChild({ streaming: true })]}
      />
    );
    fireEvent.click(document.querySelector('.sidebar-item-delegate-badge') as HTMLElement);

    expect(document.querySelector('.sidebar-item-child-abort')).toHaveAttribute(
      'title',
      'Stop this subagent',
    );
  });

  it('keeps the per-subagent abort button tooltip unchanged (zh-CN)', async () => {
    await i18n.changeLanguage('zh-CN');
    render(
      <SessionItem
        session={fakeSession({ _has_delegate_children: true, _delegate_children_count: 1 })}
        isActive={false}
        onClick={() => {}}
        delegateChildren={[fakeChild({ streaming: true })]}
      />
    );
    fireEvent.click(document.querySelector('.sidebar-item-delegate-badge') as HTMLElement);

    expect(document.querySelector('.sidebar-item-child-abort')).toHaveAttribute(
      'title',
      '中止这个子代理',
    );
  });
});

describe('stop-everything gate and placement', () => {
  /** Every rendered dropdown row, in visual order. */
  const menuOptions = () =>
    Array.from(
      document.querySelectorAll('.sidebar-item-action-menu .sidebar-item-action-opt'),
    ) as HTMLButtonElement[];

  it('is gray and inert when nothing is running (en)', () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);

    renderSession(); // idle: no active stream, no delegate children
    openMenu();

    const item = menuOpt('Stop everything now');
    expect(item).toHaveClass('sidebar-item-action-opt', 'disabled');
    expect(item).toHaveAttribute(
      'data-tooltip',
      'No running turn or subagent to stop',
    );
    expect(item).not.toHaveAttribute('title');

    fireEvent.click(item);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('is enabled while the main turn is streaming', () => {
    renderStreamingSession();
    openMenu();

    const item = menuOpt('Stop everything now');
    expect(item).not.toHaveClass('disabled');
    expect(item).not.toHaveAttribute('data-tooltip');
    expect(item).toHaveAttribute('title', 'Stop this turn and every running subagent');
  });

  it('is enabled while a delegate child is streaming', () => {
    render(
      <SessionItem
        session={fakeSession()}
        isActive={false}
        onClick={() => {}}
        delegateChildren={[fakeChild({ streaming: true })]}
      />,
    );
    openMenu();

    const item = menuOpt('Stop everything now');
    expect(item).not.toHaveClass('disabled');
    expect(item).not.toHaveAttribute('data-tooltip');
  });

  // Blind spot: `delegateChildren` is only populated after the user expands
  // the children list (useDelegateChildren fetches on setExpanded(true) and
  // only re-polls expanded parents). A parent that was never expanded has no
  // prop at all, yet the badge on the item is already showing "N running"
  // from `session._delegate_running_count` — the gate must agree with it,
  // or the item reads "nothing to stop" while the badge counts running
  // subagents (the exact scenario issue #121 serves).
  it('is enabled from the list running count when children were never expanded', () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);

    renderSession(
      fakeSession({
        _has_delegate_children: true,
        _delegate_children_count: 2,
        _delegate_running_count: 2,
        // Main turn already over: no active stream, no delegateChildren prop.
      }),
    );
    openMenu();

    const item = menuOpt('Stop everything now');
    expect(item).not.toHaveClass('disabled');
    expect(item).not.toHaveAttribute('data-tooltip');
    expect(item).toHaveAttribute('title', 'Stop this turn and every running subagent');
  });

  it('sits immediately before Delete, never first in the menu', () => {
    renderStreamingSession();
    openMenu();

    const labels = menuOptions().map((b) => b.textContent ?? '');
    expect(labels[labels.length - 1]).toContain('Delete');
    expect(labels[labels.length - 2]).toContain('Stop everything now');
    // Grouped with the destructive actions, not leading the menu.
    expect(labels[0]).not.toContain('Stop everything now');
    // It is destructive-adjacent, not irreversible: no danger styling.
    const stopItem = menuOptions()[labels.length - 2];
    expect(stopItem).not.toHaveClass('danger');
  });
});

describe('stop-scope i18n contract (en + zh-CN must stay in sync)', () => {
  const here = path.dirname(fileURLToPath(import.meta.url));
  const readSessions = (lng: string) =>
    JSON.parse(
      readFileSync(
        path.resolve(here, '../../src/i18n/locales', lng, 'common.json'),
        'utf8',
      ),
    ).sessions as Record<string, unknown>;

  it('ships the exact stop-scope copy in both locales', () => {
    const expected: Record<string, Record<string, string>> = {
      en: {
        stop_all: 'Stop everything now',
        stop_all_tooltip: 'Stop this turn and every running subagent',
        stop_all_empty: 'No running turn or subagent to stop',
        stop_turn_tooltip: 'Stop this turn (subagents keep running)',
      },
      'zh-CN': {
        stop_all: '立刻停止所有',
        stop_all_tooltip: '停止当前回合及所有正在运行的子代理',
        stop_all_empty: '没有正在运行的回合或子代理可停止',
        stop_turn_tooltip: '停止当前回合（子代理继续运行）',
      },
    };
    for (const [lng, keys] of Object.entries(expected)) {
      const sessions = readSessions(lng);
      for (const [key, value] of Object.entries(keys)) {
        expect(sessions[key], `${lng} sessions.${key}`).toBe(value);
      }
    }
  });
});
