/**
 * Regression tests for the sidebar delegate-children list.
 *
 * Issue #77 made the backend return cache-only subagent placeholders and added
 * a notifyManager bump when delegate counts change. Two frontend gaps
 * remained:
 *
 * 1. A bump that arrived while the first (or any) `/children` fetch was in
 *    flight was dropped, and the stale response became the final list (#113).
 * 2. Freshness depended entirely on WebSocket delivery. If the events socket
 *    was disconnected when a child spawned, the reconnect baseline updated the
 *    badge counts but never the child list, so the list stayed stale until a
 *    full page reload (#113, observed live).
 *
 * The hook now re-fetches on every expand and polls while the section is open;
 * live notifications only make the common case faster.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import {
  useDelegateChildren,
  DELEGATE_CHILDREN_POLL_MS,
} from '@/hooks/useDelegateChildren';
import type { DelegateChildSession } from '@/types';

interface PendingRequest {
  resolve: (children: DelegateChildSession[]) => void;
  fail: () => void;
}

function installFetchMock() {
  const pending: PendingRequest[] = [];
  const fetchMock = vi.fn(() => {
    let resolveHttp!: (value: unknown) => void;
    let rejectHttp!: (reason: unknown) => void;
    const httpResponse = new Promise((resolve, reject) => {
      resolveHttp = resolve;
      rejectHttp = reject;
    });
    pending.push({
      resolve: (children) =>
        resolveHttp({ ok: true, json: async () => ({ children }) }),
      fail: () => rejectHttp(new Error('network down')),
    });
    return httpResponse;
  });
  vi.stubGlobal('fetch', fetchMock);
  return { fetchMock, pending };
}

const child = (id: string): DelegateChildSession => ({
  id,
  title: id,
  started_at: 1000,
  ended_at: undefined,
  message_count: 1,
});

const ids = (result: { current: ReturnType<typeof useDelegateChildren> }, parentId: string) =>
  result.current.childrenByParent.get(parentId)?.map((c) => c.id);

const renderDelegateHook = () =>
  renderHook(
    ({ version }: { version: number }) => useDelegateChildren(version),
    { initialProps: { version: 0 } },
  );

describe('useDelegateChildren — list freshness', () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('refetches after a version bump that lands during the first in-flight fetch', async () => {
    const { fetchMock, pending } = installFetchMock();
    const { result, rerender } = renderDelegateHook();

    // Expand the parent: first fetch starts before the subagent exists.
    act(() => {
      result.current.setExpanded('p-1', true);
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Subagent spawns: the store bumps the version while fetch #1 is still
    // in flight. This bump must not be lost.
    rerender({ version: 1 });
    expect(fetchMock).toHaveBeenCalledTimes(1); // coalesced, no concurrent request

    // Fetch #1 resolves with the pre-spawn snapshot.
    await act(async () => {
      pending[0].resolve([]);
    });

    // The dirty flag schedules the follow-up; it now sees the new child.
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));

    await act(async () => {
      pending[1].resolve([child('sub-new')]);
    });

    await waitFor(() => {
      expect(ids(result, 'p-1')).toEqual(['sub-new']);
    });
  });

  it('coalesces several bumps during one in-flight fetch into a single follow-up', async () => {
    const { fetchMock, pending } = installFetchMock();
    const { result, rerender } = renderDelegateHook();

    act(() => {
      result.current.setExpanded('p-1', true);
    });

    rerender({ version: 1 });
    rerender({ version: 2 });
    rerender({ version: 3 });
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await act(async () => {
      pending[0].resolve([]);
    });

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));

    await act(async () => {
      pending[1].resolve([]);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('re-fetches on every expand, even when a cached list exists', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const { fetchMock, pending } = installFetchMock();
    const { result } = renderDelegateHook();

    act(() => {
      result.current.setExpanded('p-1', true);
    });
    await act(async () => {
      pending[0].resolve([child('sub-old')]);
    });
    await waitFor(() => expect(ids(result, 'p-1')).toEqual(['sub-old']));

    // Collapse and expand again: the cached list is shown immediately, but a
    // fresh request must be issued (it may have been stale for a long time).
    act(() => {
      result.current.setExpanded('p-1', false);
    });
    act(() => {
      result.current.setExpanded('p-1', true);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(ids(result, 'p-1')).toEqual(['sub-old']); // cached list still visible

    await act(async () => {
      pending[1].resolve([child('sub-new'), child('sub-old')]);
    });
    await waitFor(() => expect(ids(result, 'p-1')).toEqual(['sub-new', 'sub-old']));
  });

  it('polls while expanded and picks up a child created while notifications were missed', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const hiddenSpy = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
    const { fetchMock, pending } = installFetchMock();
    const { result } = renderDelegateHook();

    act(() => {
      result.current.setExpanded('p-1', true);
    });
    await act(async () => {
      pending[0].resolve([child('sub-old')]);
    });
    await waitFor(() => expect(ids(result, 'p-1')).toEqual(['sub-old']));

    // The child spawned while the events socket was down: no bump arrived.
    // The periodic revalidation is the only thing that can find it.
    act(() => {
      vi.advanceTimersByTime(DELEGATE_CHILDREN_POLL_MS);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);

    await act(async () => {
      pending[1].resolve([child('sub-new'), child('sub-old')]);
    });
    await waitFor(() => expect(ids(result, 'p-1')).toEqual(['sub-new', 'sub-old']));

    // Collapsing stops the polling.
    act(() => {
      result.current.setExpanded('p-1', false);
    });
    act(() => {
      vi.advanceTimersByTime(DELEGATE_CHILDREN_POLL_MS * 3);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    hiddenSpy.mockRestore();
  });

  it('does not replace the cached map when a poll returns identical rows', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
    const { pending } = installFetchMock();
    const { result } = renderDelegateHook();

    act(() => {
      result.current.setExpanded('p-1', true);
    });
    await act(async () => {
      pending[0].resolve([child('sub-old')]);
    });
    await waitFor(() => expect(ids(result, 'p-1')).toEqual(['sub-old']));
    const before = result.current.childrenByParent;

    act(() => {
      vi.advanceTimersByTime(DELEGATE_CHILDREN_POLL_MS);
    });
    await act(async () => {
      pending[1].resolve([child('sub-old')]); // same id/title/ended_at
    });

    expect(result.current.childrenByParent).toBe(before);
  });

  it('keeps the previous list when a refresh fails, and retries on the next bump', async () => {
    const { fetchMock, pending } = installFetchMock();
    const { result, rerender } = renderDelegateHook();

    act(() => {
      result.current.setExpanded('p-1', true);
    });
    await act(async () => {
      pending[0].resolve([child('sub-old')]);
    });
    await waitFor(() => expect(ids(result, 'p-1')).toEqual(['sub-old']));

    // A live-notification refresh fails — the cached list must survive.
    rerender({ version: 1 });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    await act(async () => {
      pending[1].fail();
    });
    expect(ids(result, 'p-1')).toEqual(['sub-old']);

    // A later bump retries and commits the fresh list.
    rerender({ version: 2 });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    await act(async () => {
      pending[2].resolve([child('sub-new')]);
    });
    await waitFor(() => expect(ids(result, 'p-1')).toEqual(['sub-new']));
  });
});
