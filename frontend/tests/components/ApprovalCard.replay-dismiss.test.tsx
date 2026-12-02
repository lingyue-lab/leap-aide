/**
 * ApprovalCard replay immunity + applied branch (issue #92).
 *
 * Today ApprovalCard resets its countdown on every delivery, has no
 * resolution listener, and writes a session allowlist even when the
 * respond was a no-op — so dead cards resurrect on replay/refresh and a
 * timed-out click looks like a grant.
 *
 * This file pins the fix (mirroring the ClarifyCard PR #90 shape):
 *   - a bounded 50-per-session dismissed memory stops a dead approval
 *     from reappearing when the same id is delivered again,
 *   - the countdown stays anchored to the FIRST delivery of an id,
 *   - an `approval-resolved` event closes the card — silently on
 *     reason 'stream-ended', with a notice on reason 'timeout',
 *   - a respond that comes back with `applied: false` closes the card
 *     WITHOUT writing the session allowlist and surfaces an "expired"
 *     notice.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, act, cleanup } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import ApprovalCard, { setApprovalCardCurrentSessionId } from '@/components/dialogs/ApprovalCard';
import { approvalService } from '@/services/api';
import { showInfoCard } from '@/components/dialogs/InfoCard';
import { useApprovalStore } from '@/stores/useApprovalStore';
import i18n from '@/i18n/config';

// The real module is kept for every other export (modeService imports
// `api` from it); only `respond` is replaced.
vi.mock('@/services/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/services/api')>();
  return {
    ...actual,
    approvalService: {
      ...actual.approvalService,
      respond: vi.fn(),
    },
  };
});
vi.mock('@/components/dialogs/InfoCard', () => ({
  showInfoCard: vi.fn(),
  dismissInfoCard: vi.fn(),
}));

const APPROVAL_TIMEOUT_MS = 60_000; // default approval timeout (60s)
const SYSTEM_BASE = 1_700_000_000_000;

function dispatchApproval(
  sessionId: string,
  approvalId: string,
  extra: { pattern_keys?: string[]; pattern_key?: string } = {},
) {
  act(() => {
    window.dispatchEvent(
      new CustomEvent('approval-required', {
        detail: {
          _session_id: sessionId,
          approval_id: approvalId,
          command: 'git status',
          ...extra,
        },
      }),
    );
  });
}

/** Dispatch an `approval-resolved` window event (resolution contract). */
function dispatchResolved(detail: { _session_id: string; approval_id?: string; reason?: string }) {
  act(() => {
    window.dispatchEvent(new CustomEvent('approval-resolved', { detail }));
  });
}

function mountCard(sessionId: string) {
  const view = render(<ApprovalCard />);
  act(() => {
    setApprovalCardCurrentSessionId(sessionId);
  });
  return view;
}

/** Click one of the card's three buttons (0=once, 1=session, 2=deny). */
async function clickButton(view: ReturnType<typeof render>, index: number) {
  const buttons = view.container.querySelectorAll<HTMLButtonElement>('.bg-task-btns button');
  const button = buttons[index];
  expect(button).toBeDefined();
  await act(async () => {
    button!.click();
  });
}

const cardVisible = () => document.querySelector('.bg-task-card') !== null;

/** Replace the store's addApproved with a spy, restoring it afterwards. */
function spyOnAddApproved() {
  const original = useApprovalStore.getState().addApproved;
  const spy = vi.fn(original);
  useApprovalStore.setState({ addApproved: spy });
  return {
    spy,
    restore: () => useApprovalStore.setState({ addApproved: original }),
  };
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(approvalService.respond).mockResolvedValue({ ok: true, applied: true });
});

describe('ApprovalCard replay immunity (issue #92)', () => {
  it('a responded approval never reappears when the same id is delivered again', async () => {
    const sid = 'sess-respond-replay';
    const view = mountCard(sid);
    dispatchApproval(sid, 'a1');

    expect(cardVisible()).toBe(true);

    await clickButton(view, 0); // allow once

    expect(cardVisible()).toBe(false);

    // Refresh-then-replay: the backend re-sends the now-dead approval.
    dispatchApproval(sid, 'a1');
    expect(cardVisible()).toBe(false);
  });

  it('re-delivery of the same id keeps the countdown anchored to the first delivery', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(SYSTEM_BASE);

    const sid = 'sess-replay-anchor';
    mountCard(sid);
    dispatchApproval(sid, 'a1');

    expect(cardVisible()).toBe(true);

    // Halfway through the wait the WS reconnects and the backend replays
    // the stream history — the same approval event arrives again.
    act(() => {
      vi.advanceTimersByTime(APPROVAL_TIMEOUT_MS / 2);
    });
    dispatchApproval(sid, 'a1');

    // Original deadline: 60s after the FIRST delivery.
    await act(async () => {
      vi.advanceTimersByTime(APPROVAL_TIMEOUT_MS / 2);
    });

    expect(cardVisible()).toBe(false);
    expect(approvalService.respond).toHaveBeenCalledWith(sid, 'deny', 'a1');
  });

  it('stream-ended closes the card silently', () => {
    const sid = 'sess-stream-ended';
    mountCard(sid);
    dispatchApproval(sid, 'a1');

    expect(cardVisible()).toBe(true);

    dispatchResolved({ _session_id: sid, reason: 'stream-ended' });

    expect(cardVisible()).toBe(false);
    expect(showInfoCard).not.toHaveBeenCalled();
  });

  it('a stream-ended dismissal also blocks the replay of that approval id', () => {
    const sid = 'sess-stream-ended-replay';
    mountCard(sid);
    dispatchApproval(sid, 'a1');

    // The stream ends (done/cancel). The dismissal carries NO approval_id.
    dispatchResolved({ _session_id: sid, reason: 'stream-ended' });
    expect(cardVisible()).toBe(false);

    // The backend stamps no resolution marker for a cancelled turn, so the
    // replayed `approval` event survives the server-side filter and comes
    // back — the dismissed memory must keep it from resurrecting.
    dispatchApproval(sid, 'a1');
    expect(cardVisible()).toBe(false);
  });

  it('a timeout resolution closes the card and shows the timeout notice once', () => {
    const sid = 'sess-res-timeout';
    mountCard(sid);
    dispatchApproval(sid, 'a1');

    expect(cardVisible()).toBe(true);

    dispatchResolved({ _session_id: sid, approval_id: 'a1', reason: 'timeout' });

    expect(cardVisible()).toBe(false);
    expect(showInfoCard).toHaveBeenCalledTimes(1);
    expect(showInfoCard).toHaveBeenCalledWith(sid, i18n.t('chat:approval.timeout'));

    // A duplicate delivery of the same resolved event must not repeat the notice.
    dispatchResolved({ _session_id: sid, approval_id: 'a1', reason: 'timeout' });
    expect(showInfoCard).toHaveBeenCalledTimes(1);
  });

  it('a yolo resolution closes the card WITHOUT the timeout notice', () => {
    // The YOLO switch AUTO-APPROVED the command.  Telling the user it
    // "timed out; the command was not allowed" would be a false
    // statement about a command that ran, so the notice must stay
    // silent for every reason other than 'timeout'.
    const sid = 'sess-res-yolo';
    mountCard(sid);
    dispatchApproval(sid, 'a1');

    expect(cardVisible()).toBe(true);

    dispatchResolved({ _session_id: sid, approval_id: 'a1', reason: 'yolo' });

    expect(cardVisible()).toBe(false);
    expect(showInfoCard).not.toHaveBeenCalled();
  });

  it('a yolo resolution also blocks the replay of that approval id', () => {
    const sid = 'sess-res-yolo-replay';
    mountCard(sid);
    dispatchApproval(sid, 'a1');

    dispatchResolved({ _session_id: sid, approval_id: 'a1', reason: 'yolo' });
    expect(cardVisible()).toBe(false);

    // The backend's replay filter drops the paired `approval` event, but
    // the frontend's dismissed memory is the second line of defence.
    dispatchApproval(sid, 'a1');
    expect(cardVisible()).toBe(false);
  });

  it('dismissed id memory is bounded to 50 per session', () => {
    const sid = 'sess-dismissed-cap';
    mountCard(sid);

    for (let i = 1; i <= 55; i++) {
      dispatchResolved({ _session_id: sid, approval_id: `a${i}` });
    }

    // a55 is within the 50-id cap → still remembered as dismissed.
    dispatchApproval(sid, 'a55');
    expect(cardVisible()).toBe(false);

    // a1 is the oldest and was evicted → its approval may show again.
    dispatchApproval(sid, 'a1');
    expect(cardVisible()).toBe(true);
  });
});

describe('ApprovalCard applied branch (issue #92)', () => {
  it('a respond that was not applied closes the card without allowlisting', async () => {
    vi.mocked(approvalService.respond).mockResolvedValue({ ok: true, applied: false });
    const allowlist = spyOnAddApproved();

    try {
      const sid = 'sess-applied-false';
      const view = mountCard(sid);
      dispatchApproval(sid, 'a1', { pattern_keys: ['git status'] });

      expect(cardVisible()).toBe(true);

      await clickButton(view, 1); // approve for session

      expect(allowlist.spy).not.toHaveBeenCalled();
      expect(cardVisible()).toBe(false);
      expect(showInfoCard).toHaveBeenCalledTimes(1);
      expect(showInfoCard).toHaveBeenCalledWith(sid, i18n.t('chat:approval.timeout'));
    } finally {
      allowlist.restore();
    }
  });

  it('an applied session respond still allowlists (no regression)', async () => {
    vi.mocked(approvalService.respond).mockResolvedValue({ ok: true, applied: true });
    const allowlist = spyOnAddApproved();

    try {
      const sid = 'sess-applied-true';
      const view = mountCard(sid);
      dispatchApproval(sid, 'a1', { pattern_keys: ['git status'] });

      expect(cardVisible()).toBe(true);

      await clickButton(view, 1); // approve for session

      expect(allowlist.spy).toHaveBeenCalledWith(['git status']);
      expect(cardVisible()).toBe(false);
      expect(showInfoCard).not.toHaveBeenCalled();
    } finally {
      allowlist.restore();
    }
  });
});

describe('ApprovalCard i18n contract (issue #92)', () => {
  const here = path.dirname(fileURLToPath(import.meta.url));
  const localeFile = (lng: string) =>
    path.resolve(here, '../../src/i18n/locales', lng, 'chat.json');

  it('ships a non-empty approval.timeout string in both locales', () => {
    for (const lng of ['en', 'zh-CN']) {
      const raw = readFileSync(localeFile(lng), 'utf8');
      const parsed = JSON.parse(raw) as { approval?: { timeout?: unknown } };
      const value = parsed.approval?.timeout;
      expect(typeof value, `${lng} approval.timeout must be a string`).toBe('string');
      expect((value as string).length).toBeGreaterThan(0);
    }
  });
});
