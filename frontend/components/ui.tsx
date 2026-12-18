"use client";
import type { ReactNode } from "react";

export function Card({ title, children, right, span }: { title?: string; children: ReactNode; right?: ReactNode; span?: 1 | 2 | 3 }) {
  return (
    <section className={`card span${span || 1}`}>
      {title && <header><h2>{title}</h2>{right}</header>}
      {children}
    </section>
  );
}

export function Stat({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: string }) {
  return (
    <div className="stat">
      <div className="label">{label}</div>
      <div className={`value ${tone || ""}`}>{value}</div>
      {sub && <div className="sub">{sub}</div>}
    </div>
  );
}

const TONES: Record<string, string> = {
  NORMAL: "ok", ACTIVE: "ok", ok: "ok", DONE: "ok", SUCCEEDED: "ok", PASS: "ok", CHAMPION: "ok", PAPER_TRADING: "ok",
  HALT_NEW_ORDERS: "warn", CANCEL_AND_HALT: "bad", FLATTEN: "bad", REJECTED: "bad", FAILED: "bad", RETIRED: "muted",
  PENDING: "info", RUNNING: "info", DEFERRED: "warn", warning: "warn", critical: "bad", error: "bad", denied: "bad",
  failed: "bad", disabled: "muted", OK: "ok", WARN: "warn", CRITICAL: "bad", UNKNOWN: "muted", DEAD: "bad",
};

export function Badge({ v, tone }: { v: unknown; tone?: string }) {
  const s = String(v ?? "—");
  const t = (tone && TONES[tone]) || TONES[s] || (s.startsWith("PAUSED") ? "warn" : "neutral");
  return <span className={`badge ${t}`}>{s}</span>;
}

export function Loading({ error, loading }: { error: string | null; loading: boolean }) {
  if (error) return <div className="error">Error: {error}</div>;
  if (loading) return <div className="muted pad">Loading…</div>;
  return null;
}

export function Json({ v }: { v: unknown }) {
  return <pre className="json">{JSON.stringify(v, null, 2)}</pre>;
}
