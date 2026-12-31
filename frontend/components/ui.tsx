"use client";
import Link from "next/link";
import type { ReactNode } from "react";
import { cs } from "@/lib/cs";

export function Card({ title, children, right, span }: { title?: string; children: ReactNode; right?: ReactNode; span?: 1 | 2 | 3 }) {
  return (
    <section className={`card span${span || 1}`}>
      {(title || right) && <header>{title && <h2>{title}</h2>}{right}</header>}
      {children}
    </section>
  );
}

export function Stat({ label, value, sub, tone, href }: { label: string; value: ReactNode; sub?: ReactNode; tone?: string; href?: string }) {
  const body = (
    <>
      <div className="label">{label}</div>
      <div className={`value ${tone || ""}`}>{value}</div>
      {sub && <div className="sub">{sub}</div>}
    </>
  );
  return href ? <Link className="stat" href={href}>{body}</Link> : <div className="stat">{body}</div>;
}

const TONES: Record<string, string> = {
  NORMAL: "ok", ACTIVE: "ok", ok: "ok", DONE: "ok", SUCCEEDED: "ok", PASS: "ok", CHAMPION: "ok", PAPER_TRADING: "ok",
  HALT_NEW_ORDERS: "warn", CANCEL_AND_HALT: "bad", FLATTEN: "bad", REJECTED: "bad", FAILED: "bad", RETIRED: "muted",
  PENDING: "info", RUNNING: "info", DEFERRED: "warn", warning: "warn", critical: "bad", error: "bad", denied: "bad",
  failed: "bad", disabled: "muted", OK: "ok", WARN: "warn", CRITICAL: "bad", UNKNOWN: "muted", DEAD: "bad",
};

/** A state in Czech; the system's own code stays in the tooltip, because logs and documents use it. */
export function Badge({ v, tone }: { v: unknown; tone?: string }) {
  const s = String(v ?? "—");
  const t = (tone && TONES[tone]) || TONES[s] || (s.startsWith("PAUSED") ? "warn" : "neutral");
  return <span className={`badge ${t}`} title={s}>{cs(s)}</span>;
}

export function Loading({ error, loading }: { error: string | null; loading: boolean }) {
  if (error) return <div className="error">Data se nepodařilo načíst: {error}</div>;
  if (loading) return <div className="muted pad">Načítám…</div>;
  return null;
}

export function Json({ v }: { v: unknown }) {
  return <pre className="json">{JSON.stringify(v, null, 2)}</pre>;
}

export function Segmented<T extends string>({ value, options, onChange, label }: {
  value: T; options: [T, string][]; onChange: (v: T) => void; label: string;
}) {
  return (
    <div className="seg" role="group" aria-label={label}>
      {options.map(([k, text]) => <button key={k} className={k === value ? "on" : ""} aria-pressed={k === value} onClick={() => onChange(k)}>{text}</button>)}
    </div>
  );
}
