"use client";
import { Fragment, useState } from "react";
import Table from "@/components/Table";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { api, getSession } from "@/lib/api";
import { cs } from "@/lib/cs";
import { num, short, ts } from "@/lib/format";
import { useApi } from "@/lib/useApi";

function Gauge({ label, used, limit }: { label: string; used?: number; limit: number }) {
  const u = typeof used === "number" ? used : 0;
  const w = Math.min(100, (u / limit) * 100);
  return (
    <div style={{ marginBottom: 12 }}>
      <div className="row" style={{ justifyContent: "space-between" }}><span>{label}</span><span>{num(u, 2)} % / {num(limit, 2)} %</span></div>
      <div className="bar"><div style={{ width: `${w}%`, background: w > 80 ? "var(--neg)" : w > 50 ? "var(--warn)" : "var(--pos)" }} /></div>
    </div>
  );
}

function KillSwitch({ mode, reload }: { mode: string; reload: () => void }) {
  const role = getSession()?.role;
  const [m, setM] = useState("HALT_NEW_ORDERS");
  const [reason, setReason] = useState("");
  const [token, setToken] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function post(path: string, body: object) {
    setBusy(true); setMsg(null);
    try { const r = await api(path, { method: "POST", body: JSON.stringify(body) }); setMsg(`Pojistka je teď: ${cs(r.mode)}`); reload(); }
    catch (e: any) { setMsg(e.message); } finally { setBusy(false); }
  }
  return (
    <>
      <div className="row" style={{ marginBottom: 10 }}>Teď: <Badge v={mode} /></div>
      {role === "viewer" && <p className="muted">Čtenář nemůže pojistku ovládat.</p>}
      {role !== "viewer" && (
        <div className="row" style={{ marginBottom: 10 }}>
          <select aria-label="Režim pojistky" value={m} onChange={(e) => setM(e.target.value)}>
            <option value="HALT_NEW_ORDERS">Zastavit nové příkazy (ochranné zůstanou)</option>
            <option value="CANCEL_AND_HALT">Zrušit příkazy a zastavit (ochranné zůstanou)</option>
            <option value="FLATTEN">Uzavřít pozice (jen snižování rizika)</option>
          </select>
          <input aria-label="Důvod" placeholder="Důvod" value={reason} onChange={(e) => setReason(e.target.value)} style={{ flex: 1, minWidth: 160 }} />
          <button className="danger" disabled={busy || reason.length < 3}
            onClick={() => window.confirm(`Opravdu zapnout: ${cs(m)}?`) && post("/api/risk/kill-switch/engage", { mode: m, reason })}>Zapnout pojistku</button>
        </div>)}
      {role === "admin" && mode !== "NORMAL" && (
        <div style={{ marginTop: 8 }}>
          <p className="muted">Uvolnění potřebuje povolení <code>kill_switch.release</code> podepsané klíčem vlastníka (<code>aiq owner sign</code>). Role správce nestačí.</p>
          <textarea rows={3} style={{ width: "100%" }} aria-label="Podepsané povolení" placeholder="Podepsané povolení vlastníka" value={token} onChange={(e) => setToken(e.target.value)} />
          <button disabled={busy || token.length < 10 || reason.length < 3}
            onClick={() => post("/api/risk/kill-switch/release", { reason, owner_token: token.trim() })}>Uvolnit s povolením vlastníka</button>
        </div>)}
      {msg && <p className="muted">{msg}</p>}
    </>
  );
}

export default function Risk() {
  const { data: d, error, loading, reload } = useApi("/api/risk", 15000);
  if (!d) return <Loading error={error} loading={loading} />;
  const L = d.limits, C = d.capacity || {};
  return (
    <>
      <h1>Riziko a pojistka</h1>
      <div className="stats">
        <Stat label="Pojistka obchodování" value={<Badge v={d.kill_switch.mode} />} />
        <Stat label="Skutečné obchodování" value={<Badge v={d.live_trading} />} />
        <Stat label="Plná autonomie" value={<Badge v={String(d.autonomy.full_autonomy_mode)} />} />
        <Stat label="Riziko na obchod" value={`${num(L.max_risk_per_trade_pct)} %`} sub={`páka ${L.allow_leverage ? "zapnutá" : "vypnutá"}, prodej nakrátko ${L.allow_short ? "zapnutý" : "vypnutý"}`} />
      </div>
      <div className="grid">
        <Card title="Zbývající prostor pro riziko">
          {Object.keys(C).length === 0 ? <p className="muted">Zatím nejsou data.</p> : <>
            <Gauge label="Denní ztráta" used={C.daily_loss_used_pct} limit={L.max_daily_loss_pct} />
            <Gauge label="Propad" used={C.drawdown_pct} limit={L.drawdown_suspension_pct} />
            <Gauge label="Investováno" used={C.exposure_pct} limit={L.max_aggregate_exposure_pct} />
          </>}
        </Card>
        <Card title="Pojistka obchodování" span={2}><KillSwitch mode={d.kill_switch.mode} reload={reload} /></Card>
        <Card title="Limity (jen ke čtení)">
          <dl className="kv">
            {Object.entries(L).filter(([k]) => !["correlation_groups", "max_data_age_seconds"].includes(k)).map(([k, v]) =>
              <Fragment key={k}><dt>{k}</dt><dd>{String(v)}</dd></Fragment>)}
          </dl>
        </Card>
        <Card title="Historie pojistky" span={2}>
          <Table rows={d.kill_switch.events} cols={[
            { key: "ts", label: "Čas", render: (r) => ts(r.ts) }, { key: "mode", label: "Režim", render: (r) => <Badge v={r.mode} /> },
            { key: "actor", label: "Kdo" }, { key: "reason", label: "Důvod", render: (r) => short(r.reason, 80) },
          ]} />
        </Card>
        <Card title="Příkazy zamítnuté kvůli riziku" span={2}>
          <Table rows={d.violations} empty="Žádné zamítnuté příkazy." cols={[
            { key: "created_at", label: "Čas", render: (r) => ts(r.created_at) }, { key: "strategy_id", label: "Strategie" },
            { key: "symbol", label: "Symbol" }, { key: "side", label: "Směr" }, { key: "reason", label: "Důvod", render: (r) => short(r.reason, 90) },
          ]} />
        </Card>
        <Card title="Upozornění">
          <Table rows={d.warnings} empty="Žádná upozornění." max={15} cols={[
            { key: "ts", label: "Čas", render: (r) => ts(r.ts) }, { key: "severity", label: "Závažnost", render: (r) => <Badge v={r.severity} /> },
            { key: "kind", label: "Událost" },
          ]} />
        </Card>
      </div>
    </>
  );
}
