/**
 * Small keyed fetch hook with a caller-owned cache.
 * Used for immutable or cheap lookups: safe document views and single-entry ledger lines.
 * The cache key includes the dataset, so a late response can never appear under another dataset.
 * The returned state always belongs to the current key; a value for an older key is never shown.
 */
import { useCallback, useEffect, useState } from "react";
import { describeError } from "../api/client";
import { failed, idle, loading, ready, type Loadable } from "./loadable";

interface Slot<T> {
  key: string | null;
  state: Loadable<T>;
}

/**
 * Fetches `load()` for `key` and caches the value in `cache`.
 * @param key Cache key, or null to stay idle.
 * @returns The loadable state for `key` and a `retry` function that bypasses the cache.
 */
export function useKeyedFetch<T>(
  cache: Map<string, T>,
  key: string | null,
  load: () => Promise<T>
): { state: Loadable<T>; retry: () => void } {
  const [attempt, setAttempt] = useState(0);
  const [slot, setSlot] = useState<Slot<T>>({ key: null, state: idle() });

  useEffect(() => {
    if (key === null) return;
    const hit = cache.get(key);
    if (hit !== undefined) {
      setSlot({ key, state: ready(hit) });
      return;
    }
    let cancelled = false;
    setSlot({ key, state: loading() });
    load()
      .then((value) => {
        cache.set(key, value);
        if (!cancelled) setSlot({ key, state: ready(value) });
      })
      .catch((err: unknown) => {
        if (!cancelled) setSlot({ key, state: failed(describeError(err)) });
      });
    return () => {
      cancelled = true;
    };
    // Every caller derives `load` from `key`, so `key` and `attempt` are the complete inputs.
  }, [cache, key, attempt]); // eslint-disable-line react-hooks/exhaustive-deps

  const retry = useCallback(() => {
    if (key !== null) cache.delete(key);
    setAttempt((value) => value + 1);
  }, [cache, key]);

  let state: Loadable<T>;
  if (key === null) {
    state = idle();
  } else if (slot.key === key) {
    state = slot.state;
  } else {
    const hit = cache.get(key);
    state = hit !== undefined ? ready(hit) : loading();
  }
  return { state, retry };
}
