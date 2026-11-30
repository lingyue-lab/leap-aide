/**
 * Regression tests for the sidebar delegate-children refresh.
 *
 * Issue #77 fixed the backend (/children now merges cache-only subagent
 * placeholders) and added the notifyManager bump on delegate-count changes.
 * The sidebar still had a lost-update window: `delegateChildrenVersion` only
 * refreshed parents that already had a resolved entry in the children map, so
 * a bump that arrived while the first (or any) fetch was in flight was
 * dropped. The stale in-flight response then became the final list — badge
 * shows a running subagent, expanded list does not — until the child finished.
 *
 * The hook marks a parent as tracked when the fetch starts and coalesces
 * overlapping refreshes, so the follow-up fetch always observes the child.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { useDelegateChildren } from '@/hooks/useDelegateChildren';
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

describe('useDelegateChildren — refresh coalescing', () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('refetches after a version bump that lands during the first in-flight fetch', async () => {
    const { fetchMock, pending } = installFetchMock();
    const { result, rerender } = renderHook(
      ({ version }: { version: number }) => useDelegateChildren(version),
      { initialProps: { version: 0 } },
    );

    // Expand the parent: first fetch starts before the subagent exists.
    act(() => {
      result.current.load('p-1');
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
      expect(result.current.childrenByParent.get('p-1')?.map((c) => c.id)).toEqual(['sub-new']);
    });
  });

  it('coalesces several bumps during one in-flight fetch into a single follow-up', async () => {
    const { fetchMock, pending } = installFetchMock();
    const { result, rerender } = renderHook(
      ({ version }: { version: number }) => useDelegateChildren(version),
      { initialProps: { version: 0 } },
    );

    act(() => {
      result.current.load('p-1');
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

  it('keeps the previous list when a refresh fails, and retries on the next bump', async () => {
    const { fetchMock, pending } = installFetchMock();
    const { result, rerender } = renderHook(
      ({ version }: { version: number }) => useDelegateChildren(version),
      { initialProps: { version: 0 } },
    );

    act(() => {
      result.current.load('p-1');
    });
    await act(async () => {
      pending[0].resolve([child('sub-old')]);
    });
    await waitFor(() => {
      expect(result.current.childrenByParent.get('p-1')?.map((c) => c.id)).toEqual(['sub-old']);
    });

    // A refresh fails — the cached list must survive.
    rerender({ version: 1 });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    await act(async () => {
      pending[1].fail();
    });
    expect(result.current.childrenByParent.get('p-1')?.map((c) => c.id)).toEqual(['sub-old']);

    // A later bump retries and commits the fresh list.
    rerender({ version: 2 });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    await act(async () => {
      pending[2].resolve([child('sub-new')]);
    });
    await waitFor(() => {
      expect(result.current.childrenByParent.get('p-1')?.map((c) => c.id)).toEqual(['sub-new']);
    });
  });
});
