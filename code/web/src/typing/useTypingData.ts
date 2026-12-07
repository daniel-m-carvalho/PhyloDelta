/**
 * Typing data for the leaves currently on screen.
 *
 * Only the displayed leaves are requested: a slice shows tens of leaves out of
 * tens of thousands, so the request carries just the visible sequence types.
 *
 * Several columns can be shown at once, merged into one bar. The backend
 * segments by one column per request and every isolate appears in every
 * column, so an isolate is counted once per selected column: bar lengths are
 * comparable between leaves, but are not isolate counts.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError } from "../api/client";
import type { LeafComposition, ValueCount } from "../api/types";
import type { SliceTree } from "../tree/fromSlice";

/** "Not recorded" as one category, whatever the export wrote. */
export const UNRECORDED = "(not recorded)";

export interface TypingData {
  /** Merged segments by leaf label, ready for the library's bar charts. */
  byLeaf: Map<string, LeafComposition>;
  /** Every category present, so a legend is complete before a bar is drawn. */
  categories: string[];
  /** The columns currently shown. */
  segmentKeys: string[];
  /** Every column that can segment. */
  keys: string[];
  loading: boolean;
  error: string | null;
}

const EMPTY: TypingData = {
  byLeaf: new Map(),
  categories: [],
  segmentKeys: [],
  keys: [],
  loading: false,
  error: null,
};

/**
 * The key a segment is coloured by.
 *
 * Qualified by its column when more than one is shown, because values collide
 * across columns — "Environment" is both a Source Niche and a Source Type, and
 * merging them into one swatch would claim they are the same thing. With a
 * single column the prefix is noise, so it is left off.
 */
function segmentKey(column: string, value: string, qualify: boolean): string {
  const name = value || UNRECORDED;
  return qualify ? `${column}: ${name}` : name;
}

export function datumFor(composition: LeafComposition | undefined) {
  if (!composition || composition.total <= 0) return undefined;
  const segments = composition.segments
    .filter((segment) => segment.count > 0)
    .map((segment) => ({ key: segment.value, value: segment.count }));
  // A leaf with no segments gets no datum: handed one, the library falls back
  // to keying the bar by the *leaf identifier*, making sequence types colour
  // categories of their own.
  if (segments.length === 0) return undefined;
  return { total: composition.total, segments };
}

/** Leaf labels in a slice — the real ones, not the clades folded into wedges. */
export function displayedLeafLabels(tree: SliceTree | null): string[] {
  if (!tree) return [];
  const labels: string[] = [];
  for (const storedId of tree.leaves) {
    const node = tree.byStoredId.get(storedId);
    const label = node?.metadata?.label;
    if (typeof label === "string" && label && label !== "_") labels.push(label);
  }
  return labels;
}

/** Combine one response per column into a single composition per leaf. */
export function mergeColumns(
  responses: { column: string; leaves: LeafComposition[] }[],
): Map<string, LeafComposition> {
  const qualify = responses.length > 1;
  const merged = new Map<string, LeafComposition>();

  for (const { column, leaves } of responses) {
    for (const leaf of leaves) {
      const existing = merged.get(leaf.leaf);
      const segments: ValueCount[] = leaf.segments
        .filter((segment) => segment.count > 0)
        .map((segment) => ({
          value: segmentKey(column, segment.value, qualify),
          count: segment.count,
        }));
      if (!existing) {
        merged.set(leaf.leaf, { ...leaf, segments });
        continue;
      }
      merged.set(leaf.leaf, {
        leaf: leaf.leaf,
        // Summed across columns, which is the inflation this returns openly.
        total: existing.total + leaf.total,
        available: Math.max(existing.available, leaf.available),
        segments: [...existing.segments, ...segments],
      });
    }
  }
  return merged;
}

export function useTypingData(
  isolateSet: string | null,
  tree: SliceTree | null,
  enabled: boolean,
  segmentKeys: string[],
): TypingData {
  const [keys, setKeys] = useState<string[]>([]);
  const [byLeaf, setByLeaf] = useState<Map<string, LeafComposition>>(new Map());
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const labels = useMemo(() => displayedLeafLabels(tree), [tree]);
  const labelKey = labels.join(",");
  const columnKey = segmentKeys.join(",");

  /**
   * The request that failed, so it is not immediately reissued.
   *
   * A failed fetch sets `error`, which re-renders; this keeps a re-render from
   * reissuing the same request against a backend that is down. Keyed by the
   * request rather than a boolean, so it stops a *repeat* and not a *retry*:
   * different columns, different leaves, or toggling typing off and on are
   * tried again.
   *
   * Defence in depth: the dependency list below already keeps a failure from
   * re-running the effect.
   */
  const failedRequest = useRef<string | null>(null);

  // Which columns can segment. Once per isolate set, not per slice.
  useEffect(() => {
    if (!enabled || !isolateSet) return;
    let live = true;
    api
      .isolateKeys(isolateSet)
      .then((info) => {
        if (live) setKeys(info.facets.filter((f) => f.segmentable).map((f) => f.name));
      })
      .catch(() => live && setKeys([]));
    return () => {
      live = false;
    };
  }, [enabled, isolateSet]);

  useEffect(() => {
    if (!enabled || !isolateSet || segmentKeys.length === 0 || labels.length === 0) {
      setByLeaf(new Map());
      // Turning typing off and on again is the user asking for another go.
      failedRequest.current = null;
      return;
    }
    const request = `${isolateSet}\u0000${columnKey}\u0000${labelKey}`;
    // Already tried and failed, with nothing changed since: the error is
    // already on screen, so returning here leaves it there rather than
    // clearing it and asking again.
    if (failedRequest.current === request) return;

    let live = true;
    setLoading(true);
    setError(null);
    // One request per column: the API segments by a single column at a time,
    // which is the right shape for it — the merging is a presentation choice
    // and belongs here.
    Promise.all(
      segmentKeys.map((column) =>
        api
          .compositions(isolateSet, { leaves: labels, segment_by: column })
          .then((response) => ({ column, leaves: response.leaves })),
      ),
    )
      .then((responses) => {
        if (!live) return;
        failedRequest.current = null;
        setByLeaf(mergeColumns(responses));
        setLoading(false);
      })
      .catch((failed: unknown) => {
        // Recorded before the state update, because that update is what
        // re-renders and brings the effect back here.
        failedRequest.current = request;
        if (!live) return;
        setError(failed instanceof ApiError ? failed.message : String(failed));
        setLoading(false);
      });
    return () => {
      live = false;
    };
    // `labels` and `segmentKeys` are deliberately absent: `labelKey` and
    // `columnKey` are their joined forms, compared by VALUE. Listing the arrays
    // would make an equal-but-new array refetch, and a failure loop.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, isolateSet, columnKey, labelKey]);

  const categories = useMemo(() => {
    const seen = new Set<string>();
    for (const composition of byLeaf.values()) {
      for (const segment of composition.segments) {
        if (segment.count > 0) seen.add(segment.value);
      }
    }
    return [...seen].sort((a, b) => a.localeCompare(b));
  }, [byLeaf]);

  // Memoised: consumers put this in effect dependencies, and a fresh object
  // every render would re-run such an effect every render.
  return useMemo(
    () =>
      enabled
        ? {
            byLeaf,
            categories,
            segmentKeys,
            keys,
            loading,
            error,
          }
        : EMPTY,
    [enabled, byLeaf, categories, segmentKeys, keys, loading, error],
  );
}
