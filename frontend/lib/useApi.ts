"use client";
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";

export const NET_EVENT = "aiq:net";

/** Fetch a module payload; refresh every `refreshMs` (default 30 s). Each result is announced to the top bar, so that
 *  data kept on screen after a failed refresh is never mistaken for current data. */
export function useApi<T = any>(path: string | null, refreshMs = 30000) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const load = useCallback(async () => {
    if (!path) return;
    let ok = false;
    try {
      setData(await api<T>(path));
      setError(null);
      ok = true;
    } catch (e: any) {
      setError(e?.message || String(e));
    } finally {
      setLoading(false);
      window.dispatchEvent(new CustomEvent(NET_EVENT, { detail: { path, ok } }));
    }
  }, [path]);
  useEffect(() => {
    load();
    if (!refreshMs) return;
    const id = setInterval(load, refreshMs);
    return () => clearInterval(id);
  }, [load, refreshMs]);
  return { data, error, loading, reload: load };
}
