export const dash = "—";

export function num(v: unknown, digits = 2): string {
  return typeof v === "number" && Number.isFinite(v)
    ? v.toLocaleString("en-US", { maximumFractionDigits: digits, minimumFractionDigits: 0 })
    : dash;
}

export function usd(v: unknown, digits = 2): string {
  return typeof v === "number" && Number.isFinite(v)
    ? v.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: digits })
    : dash;
}

export function czk(v: unknown): string {
  return typeof v === "number" && Number.isFinite(v) ? `${v.toLocaleString("en-US", { maximumFractionDigits: 0 })} CZK` : dash;
}

/** `v` is a fraction (0.05 = 5 %). */
export function pct(v: unknown, digits = 2): string {
  return typeof v === "number" && Number.isFinite(v) ? `${(v * 100).toFixed(digits)} %` : dash;
}

export function ts(v: unknown): string {
  if (typeof v !== "string" || !v) return dash;
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? v : d.toISOString().replace("T", " ").slice(0, 16) + " UTC";
}

export function short(v: unknown, n = 80): string {
  if (v === null || v === undefined) return dash;
  const s = typeof v === "string" ? v : JSON.stringify(v);
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

export function tone(v: unknown): "pos" | "neg" | "" {
  return typeof v === "number" && Number.isFinite(v) ? (v > 0 ? "pos" : v < 0 ? "neg" : "") : "";
}
