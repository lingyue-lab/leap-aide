import { useCallback, useEffect, useRef, useState } from 'react';
import type { DelegateChildSession } from '@/types';

interface FetchState {
  inFlight: boolean;
  dirty: boolean;
}

/**
 * Delegate (subagent) children for the sidebar, fetched lazily per parent.
 *
 * `load(parentId)` marks a parent as tracked and fetches its children now.
 * Whenever `version` changes (the store's `delegateChildrenVersion`, bumped by
 * notifyManager on a parent's delegate-count change) every tracked parent is
 * re-fetched.
 *
 * Fetches are coalesced per parent: a refresh requested while a fetch is in
 * flight only sets a dirty flag, and the next fetch starts after the in-flight
 * response commits. Firing concurrent refreshes instead would let a stale
 * response resolve last and overwrite a newer one; skipping the refresh because
 * the first fetch has not resolved yet loses the change entirely. The tracked
 * set is updated when a fetch STARTS, so a delegate change that lands during
 * the very first in-flight fetch still schedules the follow-up. Without that,
 * opening a parent's delegate list at the moment a subagent spawns could leave
 * the list stale at the pre-spawn snapshot even though the badge shows the
 * running child (#77 follow-up).
 */
export function useDelegateChildren(version: number) {
  const [childrenByParent, setChildrenByParent] = useState<Map<string, DelegateChildSession[]>>(new Map());
  const trackedParentsRef = useRef<Set<string>>(new Set());
  const fetchStateRef = useRef<Map<string, FetchState>>(new Map());

  const fetchChildren = useCallback(async (parentId: string) => {
    let state = fetchStateRef.current.get(parentId);
    if (!state) {
      state = { inFlight: false, dirty: false };
      fetchStateRef.current.set(parentId, state);
    }
    if (state.inFlight) {
      state.dirty = true;
      return;
    }
    state.inFlight = true;
    try {
      do {
        state.dirty = false;
        let children: DelegateChildSession[] | null = null;
        try {
          const res = await fetch(`/api/sessions/${parentId}/children`);
          if (res.ok) {
            const data = await res.json();
            children = data.children || [];
          }
        } catch {
          // non-fatal — the next delegate-children change retries
        }
        if (children === null) break;
        setChildrenByParent((prev) => {
          const next = new Map(prev);
          next.set(parentId, children as DelegateChildSession[]);
          return next;
        });
      } while (state.dirty);
    } finally {
      state.inFlight = false;
    }
  }, []);

  const load = useCallback((parentId: string) => {
    trackedParentsRef.current.add(parentId);
    void fetchChildren(parentId);
  }, [fetchChildren]);

  useEffect(() => {
    if (version === 0) return;
    trackedParentsRef.current.forEach((parentId) => {
      void fetchChildren(parentId);
    });
  }, [version, fetchChildren]);

  return { childrenByParent, load };
}
