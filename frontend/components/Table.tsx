"use client";
import { useState, type ReactNode } from "react";
import { short } from "@/lib/format";

export type Col<T> = { key: string; label: string; render?: (row: T) => ReactNode; align?: "right" };

export default function Table<T extends Record<string, any>>({ rows, cols, empty = "None", max = 50, onRow }: {
  rows: T[] | undefined | null; cols: Col<T>[]; empty?: string; max?: number; onRow?: (r: T) => void;
}) {
  const [all, setAll] = useState(false);
  if (!rows || rows.length === 0) return <p className="muted">{empty}</p>;
  const shown = all ? rows : rows.slice(0, max);
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>{cols.map((c) => <th key={c.key} className={c.align === "right" ? "r" : ""}>{c.label}</th>)}</tr>
        </thead>
        <tbody>
          {shown.map((r, i) => (
            <tr key={i} onClick={onRow ? () => onRow(r) : undefined} className={onRow ? "click" : ""}>
              {cols.map((c) => (
                <td key={c.key} className={c.align === "right" ? "r" : ""}>{c.render ? c.render(r) : short(r[c.key])}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > max && (
        <button className="link" onClick={() => setAll(!all)}>{all ? "Show fewer" : `Show all ${rows.length}`}</button>
      )}
    </div>
  );
}
