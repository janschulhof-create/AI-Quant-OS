export const dash = "—";
const L = "cs-CZ";
const fin = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

export function num(v: unknown, digits = 2): string {
  return fin(v) ? v.toLocaleString(L, { maximumFractionDigits: digits, minimumFractionDigits: 0, signDisplay: "negative" }) : dash;
}

export function usd(v: unknown, digits = 2): string {
  return fin(v) ? `${v.toLocaleString(L, { maximumFractionDigits: digits, minimumFractionDigits: Math.min(2, digits), signDisplay: "negative" })}\u00a0USD` : dash;
}

export function czk(v: unknown, sign = false): string {
  return fin(v) ? `${v.toLocaleString(L, { maximumFractionDigits: 0, signDisplay: sign ? "exceptZero" : "negative" })}\u00a0Kč` : dash;
}

/** `v` is a fraction (0.05 = 5 %). */
export function pct(v: unknown, digits = 2, sign = false): string {
  return fin(v) ? `${(v * 100).toLocaleString(L, { maximumFractionDigits: digits, minimumFractionDigits: digits, signDisplay: sign ? "exceptZero" : "negative" })}\u00a0%` : dash;
}

/** Local time of the viewer's computer; the API sends UTC. */
export function ts(v: unknown): string {
  if (typeof v !== "string" || !v) return dash;
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? v
    : d.toLocaleString(L, { day: "numeric", month: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit" }).replace(/ /g, "\u00a0");
}

/** A calendar day (YYYY-MM-DD or an ISO time at UTC midnight), never shifted by the time zone. */
export function day(v: unknown): string {
  const m = typeof v === "string" ? /^(\d{4})-(\d\d)-(\d\d)/.exec(v) : null;
  return m ? `${+m[3]}.\u00a0${+m[2]}.\u00a0${m[1]}` : dash;
}

export function short(v: unknown, n = 80): string {
  if (v === null || v === undefined) return dash;
  const s = typeof v === "string" ? v : JSON.stringify(v);
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

export function tone(v: unknown): "pos" | "neg" | "" {
  return fin(v) ? (v > 0 ? "pos" : v < 0 ? "neg" : "") : "";
}
