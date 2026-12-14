"use client";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import Chart from "@/components/Chart";
import Table from "@/components/Table";
import { Badge, Card, Json, Loading, Stat } from "@/components/ui";
import { api } from "@/lib/api";
import { num, pct, short, ts, usd } from "@/lib/format";
import { useApi } from "@/lib/useApi";

function Backtest({ fingerprint }: { fingerprint: string }) {
  const [split, setSplit] = useState<"development" | "validation">("validation");
  const [bt, setBt] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function run(sp: "development" | "validation") {
    setSplit(sp); setBusy(true); setErr(null);
    try { setBt(await api(`/api/research/candidates/${encodeURIComponent(fingerprint)}/backtest?split=${sp}`)); }
    catch (e: any) { setErr(e.message); setBt(null); } finally { setBusy(false); }
  }
  const m = bt?.metrics || {};
  return (
    <Card title={`Backtest · candidate ${short(fingerprint, 14)}`} span={3}
      right={<div className="tabs">{(["development", "validation"] as const).map((s) => (
        <button key={s} className={bt && s === split ? "on" : ""} disabled={busy} onClick={() => run(s)}>{s}</button>))}</div>}>
      {!bt && !err && <p className="muted">{busy ? "Running deterministic backtest…" : "Choose a split. The holdout is never displayed."}</p>}
      {err && <div className="error">{err}</div>}
      {bt && <>
        <p className="muted">{bt.label} · {bt.window[0].slice(0, 10)} → {bt.window[1].slice(0, 10)} · dataset {short(bt.dataset_id, 20)}</p>
        {bt.ledger_metrics && <p className="muted">Ledgered validation result: net return {pct(bt.ledger_metrics.net_return)}, Sharpe {num(bt.ledger_metrics.sharpe)} ·
          re-run {Math.abs((bt.ledger_metrics.net_return ?? NaN) - (m.net_return ?? NaN)) < 1e-9 ? "matches the ledger exactly" : "DIFFERS from the ledger (check data/version)"}</p>}
        <div className="stats">
          <Stat label="Net return" value={pct(m.net_return)} /><Stat label="CAGR" value={pct(m.cagr)} />
          <Stat label="Sharpe" value={num(m.sharpe)} /><Stat label="Sortino" value={num(m.sortino)} />
          <Stat label="Max drawdown" value={pct(m.max_drawdown)} tone="neg" /><Stat label="Trades" value={num(m.n_trades, 0)} />
          <Stat label="Win rate" value={pct(m.win_rate, 1)} /><Stat label="Profit factor" value={num(m.profit_factor)} />
          <Stat label="Fees + impact" value={usd((m.fees || 0) + (m.impact_costs || 0), 0)} />
        </div>
        <div className="grid">
          <Card title="Equity" span={2}><Chart series={[{ name: "equity", points: bt.equity, area: true }]} /></Card>
          <Card title="Drawdown"><Chart percent series={[{ name: "dd", points: bt.drawdown, color: "#f85149", area: true }]} /></Card>
          <Card title="Trades (latest 500)" span={3}>
            <Table rows={[...bt.trades].reverse()} max={25} cols={[
              { key: "entry", label: "Entry", render: (r) => ts(r.entry) }, { key: "exit", label: "Exit", render: (r) => r.open ? <Badge v="open" /> : ts(r.exit) },
              { key: "pnl", label: "P&L", align: "right", render: (r) => <span className={r.pnl >= 0 ? "pos" : "neg"}>{usd(r.pnl)}</span> },
            ]} />
          </Card>
        </div>
      </>}
    </Card>
  );
}

function Detail() {
  const id = useSearchParams().get("id") || "";
  const { data: d, error, loading } = useApi(id ? `/api/strategies/${encodeURIComponent(id)}` : null, 0);
  if (!id) return <p className="muted">No strategy selected.</p>;
  if (!d) return <Loading error={error} loading={loading} />;
  const st = d.strategy, ai = d.ai_strategy;
  const grammar = (d.candidates || []).filter((c: any) => !(c.spec && c.spec.ai_id));
  return (
    <>
      <h1>{id}</h1>
      <div className="stats">
        <Stat label="State" value={<Badge v={st?.state ?? ai?.status} />} />
        <Stat label="Family" value={st?.family ?? ai?.family ?? "—"} />
        <Stat label="Source" value={short(st?.research_source ?? "AI engine", 40)} />
        <Stat label="Experiments (ledger)" value={num(d.experiments.length, 0)} />
      </div>
      <div className="grid">
        {st && <Card title="Hypothesis" span={3}>
          <dl className="kv"><dt>Economic rationale</dt><dd>{st.economic_rationale || "—"}</dd>
            <dt>Known weaknesses</dt><dd>{st.known_weaknesses || "—"}</dd>
            <dt>Research source</dt><dd>{st.research_source || "—"}</dd></dl>
        </Card>}
        {grammar[0] && <Backtest fingerprint={grammar[0].fingerprint} />}
        {ai && <Card title="AI strategy (code runs only in the sandbox)" span={3}>
          <dl className="kv"><dt>Status</dt><dd><Badge v={ai.status} /></dd><dt>Verdict</dt><dd>{ai.verdict ?? "—"}</dd>
            <dt>Code hash</dt><dd>{short(ai.code_hash, 24)}</dd><dt>Hard failures</dt><dd>{short(ai.failed_hard, 200)}</dd></dl>
          {ai.critic && <><h2 style={{ marginTop: 12 }}>Critic</h2><Json v={ai.critic} /></>}
        </Card>}
        <Card title="Lifecycle transitions" span={3}>
          <Table rows={d.transitions} cols={[
            { key: "ts", label: "Time", render: (r) => ts(r.ts) }, { key: "from_state", label: "From", render: (r) => <Badge v={r.from_state} /> },
            { key: "to_state", label: "To", render: (r) => <Badge v={r.to_state} /> }, { key: "actor", label: "Actor" },
            { key: "reason", label: "Reason", render: (r) => short(r.reason, 120) },
          ]} />
        </Card>
        <Card title="Experiment ledger" span={3}>
          <Table rows={d.experiments} max={30} cols={[
            { key: "seq", label: "#", align: "right" }, { key: "ts", label: "Time", render: (r) => ts(r.ts) },
            { key: "kind", label: "Kind" }, { key: "split", label: "Split" },
            { key: "payload", label: "Result", render: (r) => short(r.payload, 140) },
          ]} />
        </Card>
        <Card title="Versions" span={3}>
          <Table rows={d.versions} cols={[
            { key: "id", label: "Version" }, { key: "code_hash", label: "Code hash", render: (r) => short(r.code_hash, 20) },
            { key: "params", label: "Params", render: (r) => short(r.params, 120) }, { key: "created_at", label: "Created", render: (r) => ts(r.created_at) },
          ]} />
        </Card>
      </div>
    </>
  );
}

export default function Page() {
  return <Suspense fallback={<div className="muted pad">Loading…</div>}><Detail /></Suspense>;
}
