/**
 * The delegate-children poll must notice a child becoming (or ceasing to
 * be) live, otherwise the sidebar's abort button never appears (issue #121
 * follow-up).
 *
 * sameChildren() decides whether a poll result differs from the previous
 * one; when it ignores the `streaming` flag it returns the OLD list and the
 * button can never show up.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { DelegateChildSession } from '@/types';
import { sameChildren } from '@/hooks/useDelegateChildren';

const child = (overrides: Partial<DelegateChildSession>): DelegateChildSession => ({
  id: 'child-1',
  title: 'Subagent Task',
  started_at: 0,
  ended_at: undefined,
  ...overrides,
} as DelegateChildSession);

describe('useDelegateChildren — the poll must see the streaming flag', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('treats a change of the streaming flag as a change', () => {
    const before = [child({ streaming: false })];
    const after = [child({ streaming: true })];

    expect(sameChildren(before, after)).toBe(false);
  });

  it('treats an unchanged streaming flag as no change', () => {
    const before = [child({ streaming: true })];
    const after = [child({ streaming: true })];

    expect(sameChildren(before, after)).toBe(true);
  });

  it('requests the status endpoint so the streaming flag arrives', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        children: [child({ streaming: true })],
        running_count: 1,
        total_count: 1,
      }),
    });
    vi.stubGlobal('fetch', fetchMock);

    const { renderHook, act } = await import('@testing-library/react');
    const { useDelegateChildren } = await import('@/hooks/useDelegateChildren');

    const { result } = renderHook(() => useDelegateChildren(0));
    await act(async () => {
      result.current.setExpanded('parent-1', true);
    });

    await vi.waitFor(() => {
      expect(fetchMock).toHaveBeenCalled();
    });
    const [url] = fetchMock.mock.calls[0];
    expect(String(url)).toContain('/api/sessions/parent-1/children/status');
  });

  it('commits a child whose streaming flag flips between two polls', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          children: [child({ streaming: false })],
          running_count: 0,
          total_count: 1,
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          children: [child({ streaming: true })],
          running_count: 1,
          total_count: 1,
        }),
      });
    vi.stubGlobal('fetch', fetchMock);

    const { renderHook, act } = await import('@testing-library/react');
    const { useDelegateChildren } = await import('@/hooks/useDelegateChildren');

    const { result } = renderHook(() => useDelegateChildren(0));
    await act(async () => {
      result.current.setExpanded('parent-1', true);
    });
    await vi.waitFor(() => {
      expect(result.current.childrenByParent.get('parent-1')?.[0]?.streaming).toBe(false);
    });

    // The child starts running: the next poll must replace the list, or the
    // abort button (gated on `child.streaming`) can never appear.
    await act(async () => {
      result.current.setExpanded('parent-1', true);
    });
    await vi.waitFor(() => {
      expect(result.current.childrenByParent.get('parent-1')?.[0]?.streaming).toBe(true);
    });
  });
});
