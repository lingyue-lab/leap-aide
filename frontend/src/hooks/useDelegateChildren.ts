import { useCallback, useEffect, useRef, useState } from 'react';
import type { DelegateChildSession } from '@/types';

/** While a delegate list is open, revalidate it at this interval. */
export const DELEGATE_CHILDREN_POLL_MS = 3000;

interface FetchState {
  inFlight: boolean;
  dirty: boolean;
}

/**
 * True when two responses describe the same rows in the same order.
 *
 * `streaming` is part of the comparison: it flips when a child starts or
 * stops running, and the sidebar's abort button is driven by it.  Leaving
 * it out would make the poll treat a started child as unchanged and the
 * button would never appear.
 */
export function sameChildren(
  previous: DelegateChildSession[] | undefined,
  next: DelegateChildSession[],
): boolean {
  if (!previous || previous.length !== next.length) return false;
  for (let i = 0; i < previous.length; i += 1) {
    const a = previous[i];
    const b = next[i];
    if (a.id !== b.id || a.title !== b.title || a.ended_at !== b.ended_at
        || a.streaming !== b.streaming) return false;
  }
  return true;
}

/**
 * Delegate (subagent) children for the sidebar.
 *
 * Freshness does NOT depend on WebSocket delivery. The open list revalidates
 * itself every DELEGATE_CHILDREN_POLL_MS, and every expand re-fetches its
 * parent. That matters because delegate-count notifications are best-effort:
 * the events socket can be disconnected (or an event can race the first
 * fetch), and a missed notification used to leave the list stale until a full
 * page reload (#77 follow-up, #113).
 *
 * `version` (the store's `delegateChildrenVersion`) still triggers an immediate
 * fetch of every open parent when a live notification does arrive, so the
 * common case stays instant instead of waiting for the next poll.
 *
 * Fetches for one parent are coalesced: a refresh requested while a fetch is
 * in flight only sets a dirty flag, and the next fetch starts after the
 * in-flight response commits. Concurrent refreshes could otherwise resolve out
 * of order and let an older response overwrite a newer one.
 */
export function useDelegateChildren(version: number) {
  const [childrenByParent, setChildrenByParent] = useState<Map<string, DelegateChildSession[]>>(new Map());
  const [expandedParents, setExpandedParents] = useState<Set<string>>(new Set());
  const expandedRef = useRef<Set<string>>(new Set());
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
          // The /status variant also reports each child's `streaming` flag,
          // which is the only signal that survives a page reload.
          const res = await fetch(`/api/sessions/${parentId}/children/status`);
          if (res.ok) {
            const data = await res.json();
            children = data.children || [];
          }
        } catch {
          // non-fatal — the next poll or notification retries
        }
        if (children === null) break;
        const nextChildren = children;
        setChildrenByParent((prev) => {
          if (sameChildren(prev.get(parentId), nextChildren)) return prev;
          const next = new Map(prev);
          next.set(parentId, nextChildren);
          return next;
        });
      } while (state.dirty);
    } finally {
      state.inFlight = false;
    }
  }, []);

  /**
   * Called by SessionItem whenever its delegate section opens or closes.
   * Opening always re-fetches, even when a cached list exists — the cache may
   * be arbitrarily old (the tab may have missed events while disconnected).
   */
  const setExpanded = useCallback((parentId: string, expanded: boolean) => {
    if (expanded) {
      expandedRef.current.add(parentId);
      setExpandedParents((prev) => {
        if (prev.has(parentId)) return prev;
        const next = new Set(prev);
        next.add(parentId);
        return next;
      });
      void fetchChildren(parentId);
    } else {
      expandedRef.current.delete(parentId);
      setExpandedParents((prev) => {
        if (!prev.has(parentId)) return prev;
        const next = new Set(prev);
        next.delete(parentId);
        return next;
      });
    }
  }, [fetchChildren]);

  // Live notifications: refresh open lists immediately (best effort).
  useEffect(() => {
    if (version === 0) return;
    expandedRef.current.forEach((parentId) => {
      void fetchChildren(parentId);
    });
  }, [version, fetchChildren]);

  // Correctness net: while any delegate list is open, keep it fresh even if
  // notifications are lost. Closed lists are re-fetched on their next expand.
  useEffect(() => {
    if (expandedParents.size === 0) return;
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      expandedRef.current.forEach((parentId) => {
        void fetchChildren(parentId);
      });
    }, DELEGATE_CHILDREN_POLL_MS);
    return () => clearInterval(timer);
  }, [expandedParents, fetchChildren]);

  return { childrenByParent, setExpanded };
}
