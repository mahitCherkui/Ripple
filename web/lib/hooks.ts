"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

export interface Loaded<T> {
  data: T | null;
  error: Error | null;
  loading: boolean;
  /** When the data last arrived, in ms. */
  loadedAt: number | null;
  reload: () => void;
}

/**
 * Fetches with `load`, then again every `refreshMs` while the tab is visible.
 * Keeps showing the last good data if a refresh fails.
 */
export function useLoad<T>(load: (() => Promise<T>) | null, deps: unknown[], refreshMs?: number): Loaded<T> {
  const [state, setState] = useState<{ data: T | null; error: Error | null; loading: boolean; loadedAt: number | null }>({
    data: null,
    error: null,
    loading: load !== null,
    loadedAt: null,
  });
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  const loadRef = useRef(load);
  // Runs before the load effect below, so it always calls the latest `load`.
  useEffect(() => {
    loadRef.current = load;
  });

  // Clear old data when the thing being loaded changes (e.g. a different stop).
  const key = JSON.stringify(deps);
  const [prevKey, setPrevKey] = useState(key);
  if (key !== prevKey) {
    setPrevKey(key);
    setState({ data: null, error: null, loading: load !== null, loadedAt: null });
  }

  useEffect(() => {
    const fn = loadRef.current;
    if (!fn) return;
    let live = true;
    setState((s) => ({ ...s, loading: true }));
    fn().then(
      (data) => live && setState({ data, error: null, loading: false, loadedAt: Date.now() }),
      (error: unknown) =>
        live && setState((s) => ({ ...s, error: error instanceof Error ? error : new Error(String(error)), loading: false })),
    );
    return () => {
      live = false;
    };
  }, [key, tick]);

  useEffect(() => {
    if (!refreshMs) return;
    const id = setInterval(() => {
      if (document.visibilityState === "visible") reload();
    }, refreshMs);
    const onVisible = () => document.visibilityState === "visible" && reload();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [refreshMs, reload]);

  return { ...state, reload };
}

/** The current time, updated every `everyMs`, so countdowns move on their own. */
export function useNow(everyMs = 15_000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), everyMs);
    return () => clearInterval(id);
  }, [everyMs]);
  return now;
}

function subscribeScheme(cb: () => void) {
  const mq = window.matchMedia("(prefers-color-scheme: dark)");
  mq.addEventListener("change", cb);
  return () => mq.removeEventListener("change", cb);
}

export function useColorScheme(): "light" | "dark" {
  return useSyncExternalStore(
    subscribeScheme,
    () => (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"),
    () => "light",
  );
}

/** A small list kept in localStorage (favorite stops). */
export function useStoredList(key: string, max = 6) {
  const [list, setList] = useState<string[]>([]);
  useEffect(() => {
    try {
      const v = JSON.parse(localStorage.getItem(key) ?? "[]");
      // eslint-disable-next-line react-hooks/set-state-in-effect -- localStorage only exists after mount
      if (Array.isArray(v)) setList(v.filter((x): x is string => typeof x === "string").slice(0, max));
    } catch {
      // ignore a corrupt entry
    }
  }, [key, max]);
  const save = (next: string[]) => {
    setList(next);
    try {
      localStorage.setItem(key, JSON.stringify(next));
    } catch {
      // private mode: keep it for this visit only
    }
  };
  return {
    list,
    has: (id: string) => list.includes(id),
    toggle: (id: string) => save(list.includes(id) ? list.filter((x) => x !== id) : [id, ...list].slice(0, max)),
  };
}
