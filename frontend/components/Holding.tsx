"use client";
// The account that only holds the market. All numbers come from /api/holding; this file only selects and rebases them.
import Link from "next/link";
import { Fragment, useMemo, useState } from "react";
import Chart, { type Mark, type Series } from "@/components/Chart";
import { Segmented } from "@/components/ui";
import { czk, day, num, pct, tone } from "@/lib/format";

type Range = "1m" | "3m" | "1y" | "all";
const RANGES: [Range, string][] = [["1m", "Měsíc"], ["3m", "3 měsíce"], ["1y", "Rok"], ["all", "Vše"]];
const DAYS: Record<Range, number> = { "1m": 31, "3m": 92, "1y": 366, all: Infinity };
const signed = (v: number) => pct(v, 1, true);
const crowns = (v: number) => czk(v);

/** What the account does next, in the words of its rules (docs/MARKET_HOLDING.md). */
function nextStep(d: any): string {
  const lo = pct(d.equity_target - d.drift_band, 0), hi = pct(d.equity_target + d.drift_band, 0);
  if (d.pending === "initial") return "Akcie se nakoupí při další zveřejněné ceně fondu.";
  if (d.pending === "new_target") return "Při další zveřejněné ceně fondu se poměr změní na nový cíl.";
  if (d.pending) return "Při další zveřejněné ceně fondu se poměr srovná zpět na cíl.";
  if (Math.abs(d.equity_share - d.equity_target) > d.drift_band)
    return "Podíl akcií je mimo pásmo. Pokud tam zůstane, srovná se po první ceně příštího měsíce.";
  return `Teď není co obchodovat. Poměr se kontroluje jednou měsíčně a srovná se, když podíl akcií opustí pásmo ${lo} až ${hi}. V prosinci stačí menší odchylka.`;
}

export function HoldingHero({ d, more = false }: { d: any; more?: boolean }) {
  const [range, setRange] = useState<Range>("all");
  const [unit, setUnit] = useState<"czk" | "pct">("czk");
  const [compare, setCompare] = useState(false);
  const days: any[] = d.days;
  const cut = useMemo(() => {
    const from = Date.parse(d.price_day) - DAYS[range] * 86400_000;
    return days.filter((x) => Date.parse(x.price_day) >= from);
  }, [days, d.price_day, range]);
  const series = useMemo<Series[]>(() => {
    const a = cut[0], start = days[0];
    if (!a) return [];
    const at = (x: any) => `${x.price_day}T00:00:00Z`;
    const p = (x: any) => x.price * x.fx;                                        // fund price in CZK
    const out: Series[] = [{ name: "Účet 60/40", area: !compare,
      points: cut.map((x) => [at(x), unit === "pct" ? x.value_czk / a.value_czk - 1 : x.value_czk]) }];
    if (compare) out.push({ name: "Jen akcie, bez nákladů", color: "--s2",
      points: cut.map((x) => [at(x), unit === "pct" ? p(x) / p(a) - 1 : d.initial_czk * p(x) / p(start)]) });
    return out;
  }, [cut, days, unit, compare, d.initial_czk]);
  const marks = useMemo<Mark[]>(() => cut.filter((x) => x.trade_czk).map((x) => ({
    t: `${x.price_day}T00:00:00Z`, up: x.trade_czk > 0, text: x.trade_czk > 0 ? "nákup" : "prodej" })), [cut]);
  const first = cut[0], change = d.value_czk / first.value_czk - 1;
  return (
    <div className="hero">
      <section className="card">
        <div className="muted">Hodnota účtu 60/40, před zdaněním</div>
        <div className="big">{czk(d.value_czk)}</div>
        <div className={`delta ${tone(change)}`}>
          {czk(d.value_czk - first.value_czk, true)} ({pct(change, 2, true)}) <span className="muted" style={{ fontWeight: 400 }}>od {day(first.price_day)} do {day(d.price_day)}</span>
        </div>
        <div className="controls">
          <Segmented label="Období" value={range} options={RANGES} onChange={setRange} />
          <div className="row">
            <button aria-pressed={compare} className={compare ? "primary" : ""} onClick={() => setCompare(!compare)}>Porovnat s akciemi</button>
            <Segmented label="Jednotka grafu" value={unit} options={[["czk", "Kč"], ["pct", "%"]]} onChange={setUnit} />
          </div>
        </div>
        <Chart daily height={300} series={series} marks={marks} format={unit === "pct" ? signed : crowns} />
        {compare && <div className="legend"><span><i style={{ background: "var(--s1)" }} />Účet 60/40</span>
          <span><i style={{ background: "var(--s2)" }} />Jen akcie, bez nákladů</span></div>}
      </section>
      <section className="card">
        <header><h2>Z čeho se skládá</h2></header>
        <div className="split">
          {d.equity_czk > 0 && <div style={{ width: `${d.equity_share * 100}%`, background: "var(--s1)" }} title={`Světové akcie ${czk(d.equity_czk)}`} />}
          <div style={{ flex: 1, background: "var(--s2)" }} title={`Hotovost ${czk(d.cash_czk)}`} />
        </div>
        <div className="hold">
          <span><i className="dot" style={{ background: "var(--s1)" }} />Světové akcie</span><b>{czk(d.equity_czk)}</b>
          <span><i className="dot" style={{ background: "var(--s2)" }} />Hotovost v korunách</span><b>{czk(d.cash_czk)}</b>
        </div>
        <Drift share={d.equity_share} target={d.equity_target} band={d.drift_band} />
        <div className="note">{nextStep(d)}</div>
        <dl className="kv" style={{ marginTop: 16 }}>{fundFacts(d).slice(1, 4).map(([k, v]) => <Fragment key={k}><dt>{k}</dt><dd>{v}</dd></Fragment>)}</dl>
        {more && <p style={{ margin: "14px 0 0" }}><Link href="/holding/">Obchody a hodnoty den po dni</Link></p>}
      </section>
    </div>
  );
}

function Drift({ share, target, band }: { share: number; target: number; band: number }) {
  const lo = Math.max(0, target - 2.5 * band), hi = Math.min(1, target + 2.5 * band);
  const x = (v: number) => `${Math.min(100, Math.max(0, ((v - lo) / (hi - lo)) * 100))}%`;
  const edge = Math.min(88, Math.max(12, ((share - lo) / (hi - lo)) * 100));
  return (
    <div role="img" aria-label={`Podíl akcií ${pct(share, 1)}, cíl ${pct(target, 0)}`}>
      <div className="gauge">
        <div className="band" style={{ left: x(target - band), width: `calc(${x(target + band)} - ${x(target - band)})` }} />
        <div className="pin" style={{ left: x(share) }} />
        <div className="now" style={{ left: `${edge}%` }}>{pct(share, 1)} v akciích</div>
      </div>
      <div className="scale">{[target - band, target, target + band].map((v) => <span key={v} style={{ left: x(v) }}>{pct(v, 0)}</span>)}</div>
    </div>
  );
}

export function fundFacts(d: any): [string, string][] {
  return [["Fond", d.fund.name], ["Cena fondu", `${num(d.price)} ${d.fund.currency}`], ["Kurz", `${num(d.fx, 3)} Kč za ${d.fund.currency}`],
    ["Cena ze dne", day(d.price_day)], ["Účet běží od", day(d.since)]];
}
