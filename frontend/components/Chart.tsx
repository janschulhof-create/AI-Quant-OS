"use client";
// Time-series chart (TradingView lightweight-charts). Points are [ISO timestamp, value]; nothing is interpolated or
// invented: an empty series renders an explicit "no data" state.
import { AreaSeries, ColorType, createChart, LineSeries, type UTCTimestamp } from "lightweight-charts";
import { useEffect, useRef } from "react";

export type Series = { name: string; points: [string, number][]; color?: string; area?: boolean };

export default function Chart({ series, height = 260, percent = false }: { series: Series[]; height?: number; percent?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const empty = series.every((s) => !s.points?.length);
  useEffect(() => {
    if (!ref.current || empty) return;
    const chart = createChart(ref.current, {
      height,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#9aa4b2", fontSize: 11 },
      grid: { vertLines: { color: "#1f2733" }, horzLines: { color: "#1f2733" } },
      rightPriceScale: { borderColor: "#2a3441" },
      timeScale: { borderColor: "#2a3441", timeVisible: true },
      localization: percent ? { priceFormatter: (v: number) => `${(v * 100).toFixed(1)}%` } : undefined,
      autoSize: true,
    });
    for (const s of series) {
      const pts = dedupe(s.points);
      if (!pts.length) continue;
      const color = s.color || "#4c9aff";
      const ser = s.area
        ? chart.addSeries(AreaSeries, { lineColor: color, topColor: color + "55", bottomColor: color + "05", lineWidth: 2 })
        : chart.addSeries(LineSeries, { color, lineWidth: 2 });
      ser.setData(pts);
    }
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [series, height, percent, empty]);
  if (empty) return <div className="empty" style={{ height }}>No data recorded yet</div>;
  return <div ref={ref} style={{ height }} />;
}

function dedupe(points: [string, number][]) {
  const m = new Map<number, number>();
  for (const [t, v] of points || []) {
    const sec = Math.floor(new Date(t).getTime() / 1000);
    if (Number.isFinite(sec) && typeof v === "number" && Number.isFinite(v)) m.set(sec, v);
  }
  return [...m.entries()].sort((a, b) => a[0] - b[0]).map(([time, value]) => ({ time: time as UTCTimestamp, value }));
}
