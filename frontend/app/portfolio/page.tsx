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
      <h1>Portfolio strategií</h1>
      <p className="lead">Simulovaný účet, na kterém smí obchodovat jen ověřené strategie. Účet 60/40 je zvlášť. Prostředí: {d.environment}.</p>
      <div className="stats">
        <Stat label="Hodnota" value={usd(d.equity)} /><Stat label="Hotovost" value={usd(d.cash)} />
        <Stat label="Investováno" value={pct(d.gross_exposure, 1)} sub={`limit ${num(lim.max_aggregate_exposure_pct)} %`} />
        <Stat label="Propad" value={pct(d.drawdown)} tone={tone(d.drawdown)} />
      </div>
      <div className="grid">
        <Card title="Pozice" span={2}>
          <Table rows={d.holdings} empty="Žádné otevřené pozice." cols={[
            { key: "symbol", label: "Symbol" }, { key: "qty", label: "Množství", align: "right", render: (r) => num(r.qty, 6) },
            { key: "avg_cost", label: "Průměrná cena", align: "right", render: (r) => usd(r.avg_cost) },
            { key: "price", label: "Poslední cena", align: "right", render: (r) => usd(r.price) },
            { key: "value", label: "Hodnota", align: "right", render: (r) => usd(r.value) },
            { key: "w", label: "Podíl", align: "right", render: (r) => pct(d.allocation[r.symbol], 1) },
          ]} />
        </Card>
        <Card title="Rozložení a limity">
          {Object.keys(d.allocation).length === 0 && <p className="muted">Nic není investováno.</p>}
          {Object.entries(d.allocation).map(([s, w]: [string, any]) => (
            <div key={s} style={{ marginBottom: 10 }}>
              <div className="row" style={{ justifyContent: "space-between" }}><span>{s}</span><span>{pct(w, 1)} / {num(lim.max_position_pct)} %</span></div>
              <div className="bar"><div style={{ width: `${Math.min(100, (w * 100 / lim.max_position_pct) * 100)}%` }} /></div>
            </div>))}
          <dl className="kv" style={{ marginTop: 12 }}>
            <dt>Nejvíc v jedné pozici</dt><dd>{num(lim.max_position_pct)} %</dd>
            <dt>Nejvíc celkem</dt><dd>{num(lim.max_aggregate_exposure_pct)} %</dd>
            <dt>Nejvíc v podobných</dt><dd>{num(lim.max_correlated_exposure_pct)} %</dd>
          </dl>
        </Card>
        <Card title="Přínos strategií" span={2}>
          <Table rows={d.strategy_contribution} empty="Žádná strategie zatím neobchodovala." cols={[
            { key: "strategy_id", label: "Strategie" }, { key: "fills", label: "Obchody", align: "right" },
            { key: "fees", label: "Poplatky", align: "right", render: (r) => usd(r.fees) },
            { key: "pnl", label: "Zisk", align: "right", render: (r) => <span className={tone(r.pnl)}>{usd(r.pnl)}</span> },
          ]} />
        </Card>
        <Card title="Souvislost strategií (denní změny zisku)">
          {keys.length < 2 ? <p className="muted">Potřebuje aspoň dvě strategie s historií.</p> : (
            <div className="table-wrap"><table><thead><tr><th />{keys.map((k) => <th key={k}>{k}</th>)}</tr></thead>
              <tbody>{keys.map((a) => <tr key={a}><th>{a}</th>{keys.map((b) => <td key={b} className="r">{num(corr[a][b], 2)}</td>)}</tr>)}</tbody></table></div>)}
        </Card>
      </div>
    </>
  );
}
