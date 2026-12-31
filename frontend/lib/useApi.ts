"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";

export const NET_EVENT = "aiq:net";

const announce = (path: string, ok: boolean | null) => window.dispatchEvent(new CustomEvent(NET_EVENT, { detail: { path, ok } }));

/** Fetch a module payload; refresh every `refreshMs` (default 30 s). Each result is announced to the top bar, so that
 *  data kept on screen after a failed refresh is never mistaken for current data. */
export function useApi<T = any>(path: string | null, refreshMs = 30000) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const shown = useRef<string | null>(null);
  const load = useCallback(async () => {
    if (!path) return;
    let ok = false;
    try {
      const d = await api<T>(path);
      if (shown.current !== path) return;                    // the person has moved on: a late answer changes nothing
      setData(d);
      setError(null);
      ok = true;
    } catch (e: any) {
      if (shown.current !== path) return;
      setError(e?.message || String(e));
    } finally {
      if (shown.current === path) {
        setLoading(false);
        announce(path, ok);
      }
    }
  }, [path]);
  useEffect(() => {
    shown.current = path;
    load();
    const id = refreshMs ? setInterval(load, refreshMs) : undefined;
    return () => {
      shown.current = null;
      clearInterval(id);
      if (path) announce(path, null);
    };
  }, [load, refreshMs, path]);
  return { data, error, loading, reload: load };
}
