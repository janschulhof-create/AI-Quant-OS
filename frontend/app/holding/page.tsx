"use client";
import { useMemo } from "react";
import Chart, { type Series } from "@/components/Chart";
import Table from "@/components/Table";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { czk, num, pct, tone } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function Holding() {
  const { data: d, error, loading } = useApi("/api/holding", 60000);
  const series = useMemo<Series[]>(() => [{ name: "Value", points: d?.history || [], area: true }], [d?.history]);
  if (!d) return <Loading error={error} loading={loading} />;
  return (
    <>
      <h1>Market Holding <span className="muted" style={{ fontSize: 13 }}>· {d.label}</span></h1>
      <p className="muted">
        Holds the market instead of trying to beat it: {d.fund.name} plus CZK cash. No orders, no real money, no AI.
      </p>
      {!d.started ? <p className="muted">Not started yet; the first daily run records the starting cash.</p> : (
        <>
          <div className="stats">
            <Stat label="Value" value={czk(d.value_czk)} sub={`price of ${d.price_day}`} />
            <Stat label={`Since ${d.since}`} value={pct(d.return)} tone={tone(d.return)} sub="before tax" />
            <Stat label="Equities" value={pct(d.equity_share, 1)} sub={`target ${pct(d.equity_target, 0)}`} />
            <Stat label="Below its peak" value={pct(d.drawdown)} sub={`worst ${pct(d.max_drawdown)}`} />
            <Stat label="Trade due" value={<Badge v={d.pending || "none"} />} sub="done at the next price" />
          </div>
          <div className="grid">
            <Card title="Value in CZK" span={2}><Chart series={series} /></Card>
            <Card title="Composition">
              <dl className="kv">
                <dt>World equities</dt><dd>{czk(d.equity_czk)}</dd>
                <dt>Cash</dt><dd>{czk(d.cash_czk)}</dd>
                <dt>Interest so far</dt><dd>{czk(d.interest_czk)}</dd>
                <dt>Trading costs so far</dt><dd>{czk(d.cost_czk)}</dd>
                <dt>Fund price</dt><dd>{num(d.price)} {d.fund.currency}</dd>
                <dt>Exchange rate</dt><dd>{num(d.fx, 3)} CZK</dd>
              </dl>
            </Card>
            <Card title="Trades (calculated)" span={3}>
              <Table rows={d.trades} empty="No trades yet." cols={[
                { key: "price_day", label: "Price day" },
                { key: "trade_czk", label: "Bought (+) / sold (−)", align: "right", render: (r) => czk(r.trade_czk) },
                { key: "cost_czk", label: "Cost", align: "right", render: (r) => czk(r.cost_czk) },
              ]} />
            </Card>
          </div>
        </>
      )}
    </>
  );
}
