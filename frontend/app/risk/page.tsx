"use client";
import { Fragment, useState } from "react";
import Table from "@/components/Table";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { api, getSession } from "@/lib/api";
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
    try { const r = await api(path, { method: "POST", body: JSON.stringify(body) }); setMsg(`Kill switch now ${r.mode}`); reload(); }
    catch (e: any) { setMsg(e.message); } finally { setBusy(false); }
  }
  return (
    <>
      <div className="row" style={{ marginBottom: 10 }}>Current mode: <Badge v={mode} /></div>
      {role === "viewer" && <p className="muted">Viewers cannot operate the kill switch.</p>}
      {role !== "viewer" && (
        <div className="row" style={{ marginBottom: 10 }}>
          <select value={m} onChange={(e) => setM(e.target.value)}>
            <option value="HALT_NEW_ORDERS">HALT_NEW_ORDERS (keeps protective stops)</option>
            <option value="CANCEL_AND_HALT">CANCEL_AND_HALT (keeps protective stops)</option>
            <option value="FLATTEN">FLATTEN (risk-reducing only)</option>
          </select>
          <input placeholder="Reason" value={reason} onChange={(e) => setReason(e.target.value)} style={{ flex: 1, minWidth: 160 }} />
          <button className="danger" disabled={busy || reason.length < 3}
            onClick={() => window.confirm(`Engage ${m}?`) && post("/api/risk/kill-switch/engage", { mode: m, reason })}>Engage</button>
        </div>)}
      {role === "admin" && mode !== "NORMAL" && (
        <div style={{ marginTop: 8 }}>
          <p className="muted">Release needs an owner-signed <code>kill_switch.release</code> token (created on the owner&apos;s machine with <code>aiq owner sign</code>). The admin role alone cannot release.</p>
          <textarea rows={3} style={{ width: "100%" }} placeholder="Owner-signed authorisation token" value={token} onChange={(e) => setToken(e.target.value)} />
          <button disabled={busy || token.length < 10 || reason.length < 3}
            onClick={() => post("/api/risk/kill-switch/release", { reason, owner_token: token.trim() })}>Release with owner token</button>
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
      <h1>Risk Center</h1>
      <div className="stats">
        <Stat label="Kill switch" value={<Badge v={d.kill_switch.mode} />} />
        <Stat label="Live trading" value={<Badge v={d.live_trading} />} />
        <Stat label="Full Autonomy Mode" value={<Badge v={String(d.autonomy.full_autonomy_mode)} />} />
        <Stat label="Risk per trade" value={`${num(L.max_risk_per_trade_pct)} %`} sub={`leverage ${L.allow_leverage ? "on" : "off"} · short ${L.allow_short ? "on" : "off"}`} />
      </div>
      <div className="grid">
        <Card title="Remaining risk capacity">
          {Object.keys(C).length === 0 ? <p className="muted">No equity data yet.</p> : <>
            <Gauge label="Daily loss" used={C.daily_loss_used_pct} limit={L.max_daily_loss_pct} />
            <Gauge label="Drawdown" used={C.drawdown_pct} limit={L.drawdown_suspension_pct} />
            <Gauge label="Gross exposure" used={C.exposure_pct} limit={L.max_aggregate_exposure_pct} />
          </>}
        </Card>
        <Card title="Kill switch" span={2}><KillSwitch mode={d.kill_switch.mode} reload={reload} /></Card>
        <Card title="Limits (config/risk, read-only)">
          <dl className="kv">
            {Object.entries(L).filter(([k]) => !["correlation_groups", "max_data_age_seconds"].includes(k)).map(([k, v]) =>
              <Fragment key={k}><dt>{k}</dt><dd>{String(v)}</dd></Fragment>)}
          </dl>
        </Card>
        <Card title="Kill switch history" span={2}>
          <Table rows={d.kill_switch.events} cols={[
            { key: "ts", label: "Time", render: (r) => ts(r.ts) }, { key: "mode", label: "Mode", render: (r) => <Badge v={r.mode} /> },
            { key: "actor", label: "Actor" }, { key: "reason", label: "Reason", render: (r) => short(r.reason, 80) },
          ]} />
        </Card>
        <Card title="Rejected orders (risk violations)" span={2}>
          <Table rows={d.violations} empty="No rejected orders." cols={[
            { key: "created_at", label: "Time", render: (r) => ts(r.created_at) }, { key: "strategy_id", label: "Strategy" },
            { key: "symbol", label: "Symbol" }, { key: "side", label: "Side" }, { key: "reason", label: "Reason", render: (r) => short(r.reason, 90) },
          ]} />
        </Card>
        <Card title="Warnings">
          <Table rows={d.warnings} empty="No warnings." max={15} cols={[
            { key: "ts", label: "Time", render: (r) => ts(r.ts) }, { key: "severity", label: "Sev", render: (r) => <Badge v={r.severity} /> },
            { key: "kind", label: "Event" },
          ]} />
        </Card>
      </div>
    </>
  );
}
