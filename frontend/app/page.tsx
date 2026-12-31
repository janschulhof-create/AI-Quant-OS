"use client";
import Link from "next/link";
import Chart from "@/components/Chart";
import Table from "@/components/Table";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { czk, num, pct, short, tone, ts, usd } from "@/lib/format";
import { useApi } from "@/lib/useApi";

/** The account that only holds the market; it has its own page and never mixes with the strategies' paper account. */
function HoldingCard() {
  const { data: h, error } = useApi("/api/holding", 60000);
  return (
    <Card title="Market holding account (paper calculation, no real money)" span={3}>
      {!h ? <p className="muted">{error ? `Not available: ${error}` : "Loading…"}</p>
        : !h.started ? <p className="muted">Not started yet; the first daily run records the starting cash.</p> : (
          <div className="stats">
            <Stat label="Value" value={czk(h.value_czk)} sub={`price of ${h.price_day}`} />
            <Stat label={`Since ${h.since}`} value={pct(h.return)} tone={tone(h.return)} sub="before tax" />
            <Stat label="World equities" value={czk(h.equity_czk)} sub={`${pct(h.equity_share, 1)}, target ${pct(h.equity_target, 0)}`} />
            <Stat label="Cash" value={czk(h.cash_czk)} sub={h.pending ? "trade due at the next price" : "no trade due"} />
          </div>
        )}
      <Link href="/holding/">Open Market Holding</Link>
    </Card>
  );
}

export default function CommandCenter() {
  const { data: d, error, loading } = useApi("/api/command-center", 20000);
  if (!d) return <Loading error={error} loading={loading} />;
  const p = d.paper;
  const states = Object.entries(d.strategy_states || {}) as [string, number][];
  const tasks = Object.entries(d.tasks || {}) as [string, number][];
  return (
    <>
      <h1>Command Center</h1>
      {error && <div className="error">Refresh failed: {error}</div>}
      <div className="stats">
        <Stat label="System output" value={<Badge v={d.system_output} />} sub={`updated ${ts(d.generated_at)}`} />
        <Stat label="Paper equity (simulated)" value={usd(p.equity)} sub={p.missing_prices?.length ? `missing prices: ${p.missing_prices.join(", ")}` : `cash ${usd(p.cash)}`} />
        <Stat label="Realized P&L" value={usd(p.realized_pnl)} tone={tone(p.realized_pnl)} sub={`unrealized ${usd(p.unrealized_pnl)}`} />
        <Stat label="Exposure / drawdown" value={pct(p.gross_exposure, 1)} sub={`drawdown ${pct(p.drawdown)}`} />
        <Stat label="Kill switch" value={<Badge v={d.kill_switch} />} sub={`live trading ${d.live_trading}`} />
        <Stat label="AI agents" value={<Badge v={d.ai.state} />}
          sub={`${usd(d.ai.spent_today_usd, 4)} / ${usd(d.ai.daily_cap_usd)} today · ${usd(d.ai.spent_month_usd, 2)} / ${usd(d.ai.monthly_cap_usd)} month`} />
      </div>
      <div className="grid">
        <HoldingCard />
        <Card title="Paper equity curve (simulated venue)" span={2}>
          <Chart series={[{ name: "equity", points: p.equity_curve, area: true }]} />
        </Card>
        <Card title="Autonomy & safety">
          <dl className="kv">
            <dt>Full Autonomy Mode</dt><dd><Badge v={String(d.autonomy.full_autonomy_mode)} /></dd>
            <dt>Live venue available</dt><dd>{String(d.autonomy.live_venue_available)}</dd>
            <dt>Authorised live capital</dt><dd>{usd(d.autonomy.mandate_max_capital_usd ?? 0)}</dd>
            <dt>AI state reason</dt><dd>{short(d.ai.reason, 60)}</dd>
          </dl>
          <h2 style={{ marginTop: 14 }}>Strategies by state</h2>
          <div className="row" style={{ marginTop: 6 }}>
            {states.length ? states.map(([k, v]) => <span key={k}><Badge v={k} /> {v}</span>) : <span className="muted">none</span>}
          </div>
          <h2 style={{ marginTop: 14 }}>Task queue</h2>
          <div className="row" style={{ marginTop: 6 }}>
            {tasks.length ? tasks.map(([k, v]) => <span key={k}><Badge v={k} /> {v}</span>) : <span className="muted">none</span>}
          </div>
        </Card>
        <Card title="Strategy performance (paper)" span={2}>
          <Table rows={d.strategy_performance} empty="No paper fills yet — no strategy has reached paper trading."
            cols={[
              { key: "strategy_id", label: "Strategy" },
              { key: "fills", label: "Fills", align: "right" },
              { key: "fees", label: "Fees", align: "right", render: (r) => usd(r.fees) },
              { key: "position_value", label: "Position value", align: "right", render: (r) => usd(r.position_value) },
              { key: "pnl", label: "P&L", align: "right", render: (r) => <span className={tone(r.pnl)}>{usd(r.pnl)}</span> },
            ]} />
        </Card>
        <Card title="Recent alerts (7 days)">
          <Table rows={d.alerts} empty="No alerts." max={12}
            cols={[
              { key: "ts", label: "Time", render: (r) => ts(r.ts) },
              { key: "severity", label: "Sev", render: (r) => <Badge v={r.severity} /> },
              { key: "kind", label: "Event" },
            ]} />
        </Card>
      </div>
    </>
  );
}
