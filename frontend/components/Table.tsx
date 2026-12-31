"use client";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { cs } from "@/lib/cs";
import { day, short, ts } from "@/lib/format";

export type Col<T> = { key: string; label: string; render?: (row: T) => ReactNode; align?: "right" };
const plain = (v: unknown) => typeof v === "string" || typeof v === "number" || typeof v === "boolean";

const norm = (s: string) => s.toLocaleLowerCase("cs").replace(/\u00a0/g, " ");
/** What a search looks through: the stored values and the way they are shown (Czech states, local dates). */
const text = (row: Record<string, any>) => norm(JSON.stringify(row) + " " + Object.values(row).filter((v) => typeof v === "string")
  .map((v) => /^\d{4}-\d\d-\d\d/.test(v) ? `${day(v)} ${v.length > 10 ? ts(v) : ""}` : cs(v)).join(" "));

/** Every field of one row in full; cells in the table are shortened. */
function Drawer({ row, onClose }: { row: Record<string, any>; onClose: () => void }) {
  const close = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const back = document.activeElement as HTMLElement | null;
    close.current?.focus();
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
      if (e.key === "Tab") { e.preventDefault(); close.current?.focus(); }
    };
    window.addEventListener("keydown", key);
    return () => { window.removeEventListener("keydown", key); back?.focus(); };
  }, [onClose]);
  return (
    <>
      <div className="veil" onClick={onClose} />
      <div className="drawer" role="dialog" aria-modal="true" aria-label="Podrobnosti">
        <header><h2>Podrobnosti</h2><button ref={close} onClick={onClose}>Zavřít</button></header>
        <p className="muted small">Názvy a hodnoty tak, jak je ukládá systém. Časy jsou v UTC.</p>
        <dl>{Object.entries(row).map(([k, v]) => (
          <div key={k}><dt>{k}</dt><dd>{v === null || v === undefined ? "—" : typeof v === "object" ? JSON.stringify(v, null, 2) : String(v)}</dd></div>))}</dl>
      </div>
    </>
  );
}

export default function Table<T extends Record<string, any>>({ rows, cols, empty = "Zatím nic", max = 10, onRow, detail = true }: {
  rows: T[] | undefined | null; cols: Col<T>[]; empty?: string; max?: number; onRow?: (r: T) => void; detail?: boolean;
}) {
  const [all, setAll] = useState(false);
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<{ key: string; dir: 1 | -1 } | null>(null);
  const [sel, setSel] = useState<T | null>(null);
  const list = useMemo(() => {
    let out = rows || [];
    const needle = norm(q.trim());
    if (needle) out = out.filter((r) => text(r).includes(needle));
    if (sort) {
      const { key, dir } = sort;
      out = [...out].sort((a, b) => {
        const x = a[key], y = b[key];
        if (!plain(x) || !plain(y)) return plain(x) ? -1 : plain(y) ? 1 : 0;      // missing values last in both directions
        return dir * (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), "cs", { numeric: true }));
      });
    }
    return out;
  }, [rows, q, sort]);
  if (!rows || rows.length === 0) return <p className="muted">{empty}</p>;
  const shown = all ? list : list.slice(0, max);
  const click = onRow || (detail ? setSel : undefined);
  return (
    <>
      {rows.length > 8 && (
        <div className="table-tools">
          <input type="search" placeholder="Hledat v tabulce" aria-label="Hledat v tabulce" value={q} onChange={(e) => setQ(e.target.value)} />
          <span className="muted small">{q ? `${list.length} z ${rows.length}` : `${rows.length} záznamů`}</span>
        </div>
      )}
      <div className="table-wrap">
        <table>
          <thead>
            <tr>{cols.map((c) => {
              const can = c.label && rows.length > 1 && rows.some((r) => plain(r[c.key]));
              const dir = sort?.key === c.key ? sort.dir : 0;
              return (
                <th key={c.key} className={c.align === "right" ? "r" : ""} aria-sort={dir ? (dir > 0 ? "ascending" : "descending") : undefined}>
                  {can ? <button title="Seřadit" onClick={() => setSort({ key: c.key, dir: dir === 1 ? -1 : 1 })}>{c.label}{dir ? (dir > 0 ? " ↑" : " ↓") : ""}</button> : c.label}
                </th>);
            })}</tr>
          </thead>
          <tbody>
            {shown.map((r, i) => (
              <tr key={i} className={click ? "click" : ""} tabIndex={click ? 0 : undefined} onClick={click ? () => click(r) : undefined}
                onKeyDown={click ? (e) => { if (e.key === "Enter" && e.target === e.currentTarget) click(r); } : undefined}>
                {cols.map((c) => (
                  <td key={c.key} className={c.align === "right" ? "r" : ""}>{c.render ? c.render(r) : short(r[c.key])}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {list.length === 0 && <p className="muted">Nic neodpovídá hledání.</p>}
      {list.length > max && (
        <button className="link" onClick={() => setAll(!all)}>{all ? "Zobrazit méně" : `Zobrazit všech ${list.length}`}</button>
      )}
      {sel && <Drawer row={sel} onClose={() => setSel(null)} />}
    </>
  );
}
