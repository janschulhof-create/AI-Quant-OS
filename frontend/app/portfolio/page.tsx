"use client";
import Table from "@/components/Table";
import { Card, Loading, Stat } from "@/components/ui";
import { num, pct, tone, usd } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function Portfolio() {
  const { data: d, error, loading } = useApi("/api/portfolio", 30000);
  if (!d) return <Loading error={error} loading={loading} />;
  const corr = d.strategy_correlation || {};
  const keys = Object.keys(corr);
  const lim = d.limits;
  return (
    <>
      <h1>Portfolio <span className="muted" style={{ fontSize: 13 }}>· {d.environment}</span></h1>
      <div className="stats">
        <Stat label="Equity" value={usd(d.equity)} /><Stat label="Cash" value={usd(d.cash)} />
        <Stat label="Gross exposure" value={pct(d.gross_exposure, 1)} sub={`limit ${num(lim.max_aggregate_exposure_pct)} %`} />
        <Stat label="Drawdown" value={pct(d.drawdown)} tone={tone(d.drawdown)} />
      </div>
      <div className="grid">
        <Card title="Holdings" span={2}>
          <Table rows={d.holdings} empty="Flat — no open positions." cols={[
            { key: "symbol", label: "Symbol" }, { key: "qty", label: "Qty", align: "right", render: (r) => num(r.qty, 6) },
            { key: "avg_cost", label: "Avg cost", align: "right", render: (r) => usd(r.avg_cost) },
            { key: "price", label: "Last price", align: "right", render: (r) => usd(r.price) },
            { key: "value", label: "Value", align: "right", render: (r) => usd(r.value) },
            { key: "w", label: "Weight", align: "right", render: (r) => pct(d.allocation[r.symbol], 1) },
          ]} />
        </Card>
        <Card title="Allocation vs limits">
          {Object.keys(d.allocation).length === 0 && <p className="muted">No allocation.</p>}
          {Object.entries(d.allocation).map(([s, w]: [string, any]) => (
            <div key={s} style={{ marginBottom: 10 }}>
              <div className="row" style={{ justifyContent: "space-between" }}><span>{s}</span><span>{pct(w, 1)} / {num(lim.max_position_pct)} %</span></div>
              <div className="bar"><div style={{ width: `${Math.min(100, (w * 100 / lim.max_position_pct) * 100)}%` }} /></div>
            </div>))}
          <dl className="kv" style={{ marginTop: 12 }}>
            <dt>Max position</dt><dd>{num(lim.max_position_pct)} %</dd>
            <dt>Max aggregate</dt><dd>{num(lim.max_aggregate_exposure_pct)} %</dd>
            <dt>Max correlated</dt><dd>{num(lim.max_correlated_exposure_pct)} %</dd>
          </dl>
        </Card>
        <Card title="Strategy contribution" span={2}>
          <Table rows={d.strategy_contribution} empty="No strategy has traded yet." cols={[
            { key: "strategy_id", label: "Strategy" }, { key: "fills", label: "Fills", align: "right" },
            { key: "fees", label: "Fees", align: "right", render: (r) => usd(r.fees) },
            { key: "pnl", label: "P&L", align: "right", render: (r) => <span className={tone(r.pnl)}>{usd(r.pnl)}</span> },
          ]} />
        </Card>
        <Card title="Strategy correlation (daily P&L changes)">
          {keys.length < 2 ? <p className="muted">Needs at least two strategies with history.</p> : (
            <div className="table-wrap"><table><thead><tr><th />{keys.map((k) => <th key={k}>{k}</th>)}</tr></thead>
              <tbody>{keys.map((a) => <tr key={a}><th>{a}</th>{keys.map((b) => <td key={b} className="r">{num(corr[a][b], 2)}</td>)}</tr>)}</tbody></table></div>)}
        </Card>
      </div>
    </>
  );
}
