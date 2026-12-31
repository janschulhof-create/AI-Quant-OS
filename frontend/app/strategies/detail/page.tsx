"use client";
import Link from "next/link";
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
    <Card title={`Zkouška na minulých datech, kandidát ${short(fingerprint, 14)}`} span={3}
      right={<div className="tabs">{(["development", "validation"] as const).map((s) => (
        <button key={s} className={bt && s === split ? "on" : ""} disabled={busy} aria-pressed={!!bt && s === split} onClick={() => run(s)}>{s === "development" ? "Vývojová data" : "Ověřovací data"}</button>))}</div>}>
      {!bt && !err && <p className="muted">{busy ? "Počítám…" : "Vyber část dat. Zapečetěná data se nikdy nezobrazují."}</p>}
      {err && <div className="error">{err}</div>}
      {bt && <>
        <p className="muted">{bt.label} · {bt.window[0].slice(0, 10)} → {bt.window[1].slice(0, 10)} · data {short(bt.dataset_id, 20)}</p>
        {bt.ledger_metrics && <p className="muted">Výsledek v evidenci: čistý výnos {pct(bt.ledger_metrics.net_return)}, Sharpe {num(bt.ledger_metrics.sharpe)} ·
          nový výpočet {Math.abs((bt.ledger_metrics.net_return ?? NaN) - (m.net_return ?? NaN)) < 1e-9 ? "přesně souhlasí s evidencí" : "SE LIŠÍ od evidence (zkontroluj data a verzi)"}</p>}
        <div className="stats">
          <Stat label="Čistý výnos" value={pct(m.net_return)} /><Stat label="Výnos ročně" value={pct(m.cagr)} />
          <Stat label="Sharpe" value={num(m.sharpe)} /><Stat label="Sortino" value={num(m.sortino)} />
          <Stat label="Nejhorší propad" value={pct(m.max_drawdown)} tone="neg" /><Stat label="Obchody" value={num(m.n_trades, 0)} />
          <Stat label="Podíl ziskových" value={pct(m.win_rate, 1)} /><Stat label="Poměr zisků a ztrát" value={num(m.profit_factor)} />
          <Stat label="Poplatky a dopad" value={usd((m.fees || 0) + (m.impact_costs || 0), 0)} />
        </div>
        <div className="grid">
          <Card title="Hodnota" span={2}><Chart series={[{ name: "Hodnota", points: bt.equity, area: true }]} /></Card>
          <Card title="Propad"><Chart percent series={[{ name: "Propad", points: bt.drawdown, color: "--s2", area: true }]} /></Card>
          <Card title="Obchody (posledních 500)" span={3}>
            <Table rows={[...bt.trades].reverse()} max={25} cols={[
              { key: "entry", label: "Vstup", render: (r) => ts(r.entry) }, { key: "exit", label: "Výstup", render: (r) => r.open ? <Badge v="open" /> : ts(r.exit) },
              { key: "pnl", label: "Zisk", align: "right", render: (r) => <span className={r.pnl >= 0 ? "pos" : "neg"}>{usd(r.pnl)}</span> },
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
  if (!id) return <p className="muted">Není vybraná žádná strategie.</p>;
  if (!d) return <Loading error={error} loading={loading} />;
  const st = d.strategy, ai = d.ai_strategy;
  const grammar = (d.candidates || []).filter((c: any) => !(c.spec && c.spec.ai_id));
  return (
    <>
      <p><Link href="/strategies/">Zpět do laboratoře</Link></p>
      <h1>{id}</h1>
      <div className="stats">
        <Stat label="Stav" value={<Badge v={st?.state ?? ai?.status} />} />
        <Stat label="Rodina" value={st?.family ?? ai?.family ?? "—"} />
        <Stat label="Zdroj" value={short(st?.research_source ?? "AI engine", 40)} />
        <Stat label="Pokusy v evidenci" value={num(d.experiments.length, 0)} />
      </div>
      <div className="grid">
        {st && <Card title="Hypotéza" span={3}>
          <dl className="kv"><dt>Ekonomické zdůvodnění</dt><dd>{st.economic_rationale || "—"}</dd>
            <dt>Známé slabiny</dt><dd>{st.known_weaknesses || "—"}</dd>
            <dt>Zdroj</dt><dd>{st.research_source || "—"}</dd></dl>
        </Card>}
        {grammar[0] && <Backtest fingerprint={grammar[0].fingerprint} />}
        {ai && <Card title="Strategie AI (kód běží jen v odděleném prostředí)" span={3}>
          <dl className="kv"><dt>Stav</dt><dd><Badge v={ai.status} /></dd><dt>Verdikt</dt><dd>{ai.verdict ?? "—"}</dd>
            <dt>Otisk kódu</dt><dd>{short(ai.code_hash, 24)}</dd><dt>Nesplněné podmínky</dt><dd>{short(ai.failed_hard, 200)}</dd></dl>
          {ai.critic && <><h2 style={{ marginTop: 12 }}>Kritik</h2><Json v={ai.critic} /></>}
        </Card>}
        <Card title="Změny stavu" span={3}>
          <Table rows={d.transitions} cols={[
            { key: "ts", label: "Čas", render: (r) => ts(r.ts) }, { key: "from_state", label: "Z", render: (r) => <Badge v={r.from_state} /> },
            { key: "to_state", label: "Do", render: (r) => <Badge v={r.to_state} /> }, { key: "actor", label: "Kdo" },
            { key: "reason", label: "Důvod", render: (r) => short(r.reason, 120) },
          ]} />
        </Card>
        <Card title="Evidence pokusů" span={3}>
          <Table rows={d.experiments} max={30} cols={[
            { key: "seq", label: "#", align: "right" }, { key: "ts", label: "Čas", render: (r) => ts(r.ts) },
            { key: "kind", label: "Druh" }, { key: "split", label: "Část dat" },
            { key: "payload", label: "Výsledek", render: (r) => short(r.payload, 140) },
          ]} />
        </Card>
        <Card title="Verze" span={3}>
          <Table rows={d.versions} cols={[
            { key: "id", label: "Verze" }, { key: "code_hash", label: "Otisk kódu", render: (r) => short(r.code_hash, 20) },
            { key: "params", label: "Parametry", render: (r) => short(r.params, 120) }, { key: "created_at", label: "Vytvořeno", render: (r) => ts(r.created_at) },
          ]} />
        </Card>
      </div>
    </>
  );
}

export default function Page() {
  return <Suspense fallback={<div className="muted pad">Načítám…</div>}><Detail /></Suspense>;
}
