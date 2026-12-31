"use client";
// Time-series chart (TradingView lightweight-charts). Points are [ISO timestamp, value]; nothing is interpolated or
// invented: an empty series renders an explicit "no data" state.
import { AreaSeries, ColorType, createChart, createSeriesMarkers, LineSeries, type UTCTimestamp } from "lightweight-charts";
import { useEffect, useRef, useState } from "react";
import { num, pct } from "@/lib/format";
import { cssVar, THEME_EVENT } from "@/lib/theme";

export type Series = { name: string; points: [string, number][]; color?: string; area?: boolean };
export type Mark = { t: string; text: string; up: boolean };
type Tip = { x: number; right: boolean; when: string; rows: { name: string; color: string; value: string }[] } | null;

/** `color` is a CSS variable name such as "--s1". `daily`: the points are calendar days, not moments. */
export default function Chart({ series, height = 260, percent = false, daily = false, format, marks }: {
  series: Series[]; height?: number; percent?: boolean; daily?: boolean; format?: (v: number) => string; marks?: Mark[];
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [tip, setTip] = useState<Tip>(null);
  const [theme, setTheme] = useState(0);
  const empty = series.every((s) => !s.points?.length);
  useEffect(() => {
    const on = () => setTheme((n) => n + 1);
    window.addEventListener(THEME_EVENT, on);
    return () => window.removeEventListener(THEME_EVENT, on);
  }, []);
  useEffect(() => {
    if (!ref.current || empty) return;
    const el = ref.current;
    const fmt = format || (percent ? (v: number) => pct(v, 1) : (v: number) => num(v));
    const grid = cssVar("--grid"), line = cssVar("--line");
    const zone = daily ? "UTC" : undefined;
    const date = (t: number) => new Date(t * 1000).toLocaleString("cs-CZ", daily
      ? { timeZone: zone, day: "numeric", month: "long", year: "numeric" }
      : { day: "numeric", month: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit" });
    const chart = createChart(el, {
      height,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: cssVar("--muted"), fontSize: 12, fontFamily: getComputedStyle(el).fontFamily },
      grid: { vertLines: { visible: false }, horzLines: { color: grid } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderColor: line, timeVisible: !daily,
        tickMarkFormatter: (t: any, type: number) => new Date(Number(t) * 1000).toLocaleString("cs-CZ",
          type === 0 ? { timeZone: zone, year: "numeric" } : type === 1 ? { timeZone: zone, month: "short" }
            : type === 2 ? { timeZone: zone, day: "numeric", month: "numeric" } : { hour: "2-digit", minute: "2-digit" }) },
      crosshair: { vertLine: { labelVisible: false }, horzLine: { visible: false, labelVisible: false } },
      localization: { locale: "cs-CZ", priceFormatter: fmt },
      handleScroll: { vertTouchDrag: false }, handleScale: { mouseWheel: false },       // the page keeps scrolling over a chart
      autoSize: true,
    });
    const drawn = series.map((s, i) => {
      const color = cssVar(s.color || (i ? "--s2" : "--s1"));
      const pts = dedupe(s.points);
      const opts = { lineWidth: 2 as const, priceLineVisible: false, lastValueVisible: series.length === 1, crosshairMarkerRadius: 5 };
      const ser = s.area
        ? chart.addSeries(AreaSeries, { ...opts, lineColor: color, topColor: color + "40", bottomColor: color + "00" })
        : chart.addSeries(LineSeries, { ...opts, color });
      ser.setData(pts);
      if (i === 0 && marks?.length && pts.length) {
        const known = new Set<number>(pts.map((p) => p.time));
        createSeriesMarkers(ser, marks.map((m) => ({ time: sec(m.t) as UTCTimestamp, position: "aboveBar" as const,
          shape: m.up ? "arrowUp" as const : "arrowDown" as const, color: cssVar("--text"), text: m.text }))
          .filter((m) => known.has(m.time)).sort((a, b) => a.time - b.time));
      }
      return { ser, name: s.name, color };
    });
    const n = Math.max(...drawn.map((x) => x.ser.data().length)), pad = Math.max(0.4, n * 0.035);
    chart.timeScale().setVisibleLogicalRange({ from: marks?.length ? -2.5 * pad : -pad, to: n - 1 + pad });         // room for marks at the ends
    chart.subscribeCrosshairMove((p) => {
      if (!p.time || !p.point) return setTip(null);
      const rows = drawn.flatMap(({ ser, name, color }) => {
        const d = p.seriesData.get(ser) as { value?: number } | undefined;
        return typeof d?.value === "number" ? [{ name, color, value: fmt(d.value) }] : [];
      });
      setTip(rows.length ? { x: p.point.x, right: p.point.x > el.clientWidth / 2, when: date(Number(p.time)), rows } : null);
    });
    return () => { setTip(null); chart.remove(); };
  }, [series, height, percent, empty, daily, format, marks, theme]);
  if (empty) return <div className="empty" style={{ height: Math.min(height, 120) }}>Zatím tu nejsou žádná data</div>;
  return (
    <div className="chart" role="img" aria-label={`Graf: ${series.map((s) => s.name).join(", ")}`} onMouseLeave={() => setTip(null)}>
      <div ref={ref} style={{ height }} />
      {tip && (
        <div className="tip" style={tip.right ? { right: `calc(100% - ${tip.x - 14}px)` } : { left: tip.x + 14 }}>
          <span className="muted">{tip.when}</span>
          {tip.rows.map((r) => <div key={r.name}><i style={{ background: r.color }} /><b>{r.value}</b><span className="muted">{r.name}</span></div>)}
        </div>
      )}
    </div>
  );
}

const sec = (t: string) => Math.floor(new Date(t).getTime() / 1000);

function dedupe(points: [string, number][]) {
  const m = new Map<number, number>();
  for (const [t, v] of points || []) {
    const at = sec(t);
    if (Number.isFinite(at) && typeof v === "number" && Number.isFinite(v)) m.set(at, v);
  }
  return [...m.entries()].sort((a, b) => a[0] - b[0]).map(([time, value]) => ({ time: time as UTCTimestamp, value }));
}
