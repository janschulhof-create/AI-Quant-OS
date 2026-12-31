"use client";
import { useMemo } from "react";
import Chart, { type Series } from "@/components/Chart";
import { HoldingHero } from "@/components/Holding";
import Table from "@/components/Table";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { cs } from "@/lib/cs";
import { num, pct, short, tone, ts, usd } from "@/lib/format";
import { useApi } from "@/lib/useApi";

function Budget({ label, spent, cap }: { label: string; spent: number; cap: number }) {
  return (
    <div style={{ marginBottom: 12 }}>
      <div className="row" style={{ justifyContent: "space-between" }}><span>{label}</span><span>{usd(spent)} z {usd(cap)}</span></div>
      <div className="bar"><div style={{ width: `${cap > 0 ? Math.min(100, (spent / cap) * 100) : 0}%` }} /></div>
    </div>
  );
}

/** The worst of the checks made now, the last full check (it alone covers data and records in depth) and both record chains. */
function systemState(o: any) {
  const all: string[] = Object.values({ ...(o?.guardian?.last_run?.checks || {}), ...(o?.guardian?.live?.checks || {}) }).map((c: any) => c.status);
  if (o) for (const a of [o.audit.experiment_ledger, o.audit.api_audit]) all.push(a.intact ? "OK" : "CRITICAL");
  const bad = all.filter((s) => s !== "OK");
  return { state: bad.includes("CRITICAL") ? "CRITICAL" : bad.length ? "WARN" : "OK", warn: bad.length, count: all.length };
}

export default function Overview() {
  const hold = useApi("/api/holding", 60000);
  const { data: d, error, loading } = useApi("/api/command-center", 20000);
  const curve = useMemo<Series[]>(() => [{ name: "Hodnota", points: d?.paper.equity_curve || [], area: true }], [d?.paper.equity_curve]);
  const h = hold.data;
  const ops = useApi("/api/operations", 300000);
  const { state, warn, count } = systemState(ops.data);
  return (
    <>
      <h1>Přehled</h1>
      <p className="lead">Jak si vede účet 60/40 a jestli je systém v pořádku. Účet jen drží trh, není to ověřená strategie.</p>
      {!h ? <Loading error={hold.error} loading={hold.loading} />
        : !h.started ? <p className="muted">Účet 60/40 ještě nezačal. Založí ho první denní výpočet.</p>
          : <HoldingHero d={h} more />}
      {!d ? <Loading error={error} loading={loading} /> : <>
        <div className="section"><h2>Systém</h2></div>
        <div className="stats">
          <Stat href="/operations/" label="Provoz" value={ops.data ? <Badge v={state} /> : "…"}
            sub={ops.error ? "stav se nepodařilo zjistit" : !ops.data ? "zjišťuji" : warn ? `${warn} z ${count} kontrol hlásí potíž` : `${count} kontrol bez potíží`} />
          <Stat href="/strategies/" label="Strategie" value={<Badge v={d.system_output} />} sub={d.system_output === "NO TRADE" ? "žádná nesplnila podmínky pro obchodování" : undefined} />
          <Stat href="/risk/" label="Pojistka obchodování" value={<Badge v={d.kill_switch} />} sub="týká se jen strategií" />
          <Stat href="/agents/" label="AI agenti" value={<Badge v={d.ai.state} />} sub={d.ai.reason ? short(d.ai.reason, 60) : undefined} />
          <Stat href="/live/" label="Skutečné obchody" value={<Badge v={d.live_trading} />}
            sub={`povolený kapitál ${usd(d.autonomy.mandate_max_capital_usd ?? 0, 0)}, plná autonomie: ${cs(String(d.autonomy.full_autonomy_mode)).toLowerCase()}`} />
        </div>
        <div className="grid">
          <Card title="Upozornění za 7 dní" span={2}>
            <Table rows={d.alerts} empty="Žádná upozornění." max={6} cols={[
              { key: "ts", label: "Čas", render: (r) => ts(r.ts) },
              { key: "severity", label: "Závažnost", render: (r) => <Badge v={r.severity} /> },
              { key: "kind", label: "Událost" },
            ]} />
          </Card>
          <Card title="Útrata za AI">
            <Budget label="Dnes" spent={d.ai.spent_today_usd} cap={d.ai.daily_cap_usd} />
            <Budget label="Tento měsíc" spent={d.ai.spent_month_usd} cap={d.ai.monthly_cap_usd} />
            <h2 style={{ marginTop: 18 }}>Úlohy</h2>
            <div className="row" style={{ marginTop: 8 }}>
              {Object.entries(d.tasks || {}).map(([k, v]) => <span key={k}><Badge v={k} /> {num(v, 0)}</span>)}
            </div>
          </Card>
        </div>
        <div className="section"><h2>Simulovaný účet strategií</h2><p>Oddělený od účtu 60/40. Obchoduje jen se strategií, která projde ověřením.</p></div>
        <div className="stats">
          <Stat href="/portfolio/" label="Hodnota" value={usd(d.paper.equity)}
            sub={d.paper.missing_prices?.length ? `chybí ceny: ${d.paper.missing_prices.join(", ")}` : `hotovost ${usd(d.paper.cash)}`} />
          <Stat label="Uzavřený zisk" value={usd(d.paper.realized_pnl)} tone={tone(d.paper.realized_pnl)} sub={`otevřený ${usd(d.paper.unrealized_pnl)}`} />
          <Stat label="Investováno" value={pct(d.paper.gross_exposure, 1)} sub={`pod maximem ${pct(d.paper.drawdown)}`} />
        </div>
        <div className="grid">
          <Card title="Vývoj účtu strategií" span={2}><Chart series={curve} /></Card>
          <Card title="Strategie podle stavu">
            <div className="row">{Object.entries(d.strategy_states || {}).length
              ? Object.entries(d.strategy_states).map(([k, v]) => <span key={k}><Badge v={k} /> {num(v, 0)}</span>) : <span className="muted">Žádné</span>}</div>
          </Card>
          <Card title="Výsledky strategií" span={3}>
            <Table rows={d.strategy_performance} empty="Zatím žádné obchody. Žádná strategie nepostoupila do simulovaného obchodování." cols={[
              { key: "strategy_id", label: "Strategie" },
              { key: "fills", label: "Obchody", align: "right" },
              { key: "fees", label: "Poplatky", align: "right", render: (r) => usd(r.fees) },
              { key: "position_value", label: "Hodnota pozice", align: "right", render: (r) => usd(r.position_value) },
              { key: "pnl", label: "Zisk", align: "right", render: (r) => <span className={tone(r.pnl)}>{usd(r.pnl)}</span> },
            ]} />
          </Card>
        </div>
      </>}
    </>
  );
}
