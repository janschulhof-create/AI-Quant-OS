"use client";
import { Fragment, useMemo } from "react";
import { fundFacts, HoldingHero } from "@/components/Holding";
import Table from "@/components/Table";
import { Card, Loading, Stat } from "@/components/ui";
import { czk, day, num, pct, tone } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function Holding() {
  const { data: d, error, loading } = useApi("/api/holding", 60000);
  const days = useMemo(() => [...(d?.days || [])].reverse(), [d?.days]);
  if (!d) return <Loading error={error} loading={loading} />;
  return (
    <>
      <h1>Účet 60/40</h1>
      <p className="lead">Drží světový akciový fond a koruny místo snahy trh porazit. Jde o výpočet na skutečných cenách: bez příkazů,
        bez skutečných peněz, bez AI. Není to ověřená strategie.</p>
      {!d.started ? <p className="muted">Účet ještě nezačal. Založí ho první denní výpočet.</p> : (
        <>
          <HoldingHero d={d} />
          <div className="stats">
            <Stat label="Výnos od začátku" value={pct(d.return, 2, true)} tone={tone(d.return)} sub="před zdaněním" />
            <Stat label="Pod dosavadním maximem" value={pct(d.drawdown)} sub={`nejhůře ${pct(d.max_drawdown)}`} />
            <Stat label="Úrok z hotovosti" value={czk(d.interest_czk)} sub="celkem" />
            <Stat label="Náklady obchodů" value={czk(d.cost_czk)} sub="celkem" />
          </div>
          <div className="grid">
            <Card title="Obchody" span={2}>
              <Table rows={d.trades} empty="Zatím žádný obchod." cols={[
                { key: "price_day", label: "Cena ze dne", render: (r) => day(r.price_day) },
                { key: "trade_czk", label: "Nákup (+) nebo prodej (−)", align: "right", render: (r) => czk(r.trade_czk, true) },
                { key: "cost_czk", label: "Náklady", align: "right", render: (r) => czk(r.cost_czk) },
              ]} />
            </Card>
            <Card title="Fond a kurz">
              <dl className="kv">{fundFacts(d).map(([k, v]) => <Fragment key={k}><dt>{k}</dt><dd>{v}</dd></Fragment>)}</dl>
            </Card>
            <Card title="Den po dni" span={3}>
              <Table rows={days} cols={[
                { key: "price_day", label: "Den", render: (r) => day(r.price_day) },
                { key: "value_czk", label: "Hodnota", align: "right", render: (r) => czk(r.value_czk) },
                { key: "equity_czk", label: "Akcie", align: "right", render: (r) => czk(r.equity_czk) },
                { key: "cash_czk", label: "Hotovost", align: "right", render: (r) => czk(r.cash_czk) },
                { key: "price", label: `Cena fondu (${d.fund.currency})`, align: "right", render: (r) => num(r.price) },
                { key: "fx", label: "Kurz", align: "right", render: (r) => num(r.fx, 3) },
              ]} />
            </Card>
          </div>
        </>
      )}
    </>
  );
}
