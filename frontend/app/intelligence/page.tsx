"use client";
import { useState } from "react";
import Table from "@/components/Table";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { num, pct, short, ts } from "@/lib/format";
import { useApi } from "@/lib/useApi";

// External links: only http(s) URLs, never followed with the referrer or opener.
function Ext({ href, children }: { href: string; children: React.ReactNode }) {
  if (!/^https?:\/\//i.test(href || "")) return <>{children}</>;
  return <a href={href} target="_blank" rel="noopener noreferrer nofollow">{children}</a>;
}

const CATS = ["", "crypto_news", "news", "macro", "calendar", "regulatory", "exchange_incident", "sentiment"];

export default function Intelligence() {
  const [cat, setCat] = useState("");
  const { data: d, error, loading } = useApi(`/api/intelligence${cat ? `?category=${cat}` : ""}`, 60000);
  if (!d) return <Loading error={error} loading={loading} />;
  const O = d.observed, A = d.ai.analyses || [];
  const latest = A.find((a: any) => a.status === "ok");
  const fg = O.sentiment_observations?.[0];
  const highWarn = O.conditions.flatMap((c: any) => (c.warnings || []).filter((w: any) => w.severity === "high").map((w: any) => ({ ...w, where: `${c.symbol} ${c.timeframe}` })));
  return (
    <>
      <h1>Market Intelligence</h1>
      <div className="stats">
        <Stat label="Fear & Greed (observed)" value={fg ? num(fg.context?.values?.fear_greed, 0) : "—"} sub={fg ? `${fg.context?.values?.classification} · ${ts(fg.available_at)}` : "no observation yet"} />
        <Stat label="AI sentiment (interpretation)" value={latest ? num(latest.sentiment, 2) : "—"}
          sub={latest ? `uncertainty ${pct(latest.uncertainty, 0)} · ${latest.assessment?.regime_view}` : "no analysis yet"} />
        <Stat label="High-severity warnings" value={num(highWarn.length, 0)} />
        <Stat label="Sources with data" value={`${d.sources.filter((s: any) => s.items > 0).length} / ${d.sources.length}`} />
      </div>
      <div className="grid">
        <Card title="Observed · market conditions (deterministic, verified market data)" span={3}>
          <Table rows={O.conditions} empty="Not computed yet." cols={[
            { key: "symbol", label: "Symbol" }, { key: "timeframe", label: "TF" },
            { key: "regime", label: "Regime", render: (r) => <Badge v={r.regime} /> },
            { key: "as_of", label: "Last bar", render: (r) => ts(r.as_of) },
            { key: "age", label: "Data age", align: "right", render: (r) => `${num(r.metrics?.data_age_hours, 1)} h` },
            { key: "vol", label: "Ann. vol", align: "right", render: (r) => pct(r.metrics?.realized_vol_ann, 0) },
            { key: "volp", label: "Vol pct (1y)", align: "right", render: (r) => pct(r.metrics?.vol_percentile_1y, 0) },
            { key: "vr", label: "Volume vs median", align: "right", render: (r) => `${num(r.metrics?.volume_ratio, 2)}×` },
            { key: "ilq", label: "Illiquidity pct", align: "right", render: (r) => pct(r.metrics?.illiquidity_percentile_1y, 0) },
            { key: "dd", label: "From 1y high", align: "right", render: (r) => pct(r.metrics?.drawdown_from_1y_high, 0) },
            { key: "w", label: "Warnings", render: (r) => (r.warnings || []).map((w: any, i: number) => <span key={i} style={{ marginRight: 4 }}><Badge v={`${w.severity} ${w.kind}`} tone={w.severity === "high" ? "critical" : "warning"} /></span>) },
          ]} />
          <p className="muted" style={{ fontSize: 12 }}>{d.policy.point_in_time}.</p>
        </Card>
        <Card title="AI interpretation (Market Intelligence Agent)" span={2}>
          {!latest ? <p className="muted">No AI assessment yet{A[0] ? ` (last run: ${A[0].status}${A[0].assessment?.reason ? `, ${A[0].assessment.reason}` : ""})` : ""}.</p> : <>
            <p className="muted" style={{ fontSize: 12 }}>{d.ai.label} · model {latest.model} · window {ts(latest.window_start)} → {ts(latest.window_end)} · {latest.item_ids.length} items</p>
            <p>{latest.assessment.summary}</p>
            {latest.assessment.possible_prompt_injection && <div className="error">The agent flagged possible prompt injection in the inputs.</div>}
            {(latest.assessment.unsupported_events?.length > 0 || latest.assessment.uncited_numbers?.length > 0) && <div className="error">
              Claim check: {latest.assessment.unsupported_events?.length || 0} event(s) not supported by their cited items were withheld
              {latest.assessment.uncited_numbers?.length > 0 ? `; numbers without a source in the summary: ${latest.assessment.uncited_numbers.join(", ")}` : ""}.</div>}
            <Table rows={latest.assessment.key_events} cols={[
              { key: "fact", label: "Reported fact (cited)", render: (r) => short(r.fact, 160) },
              { key: "interpretation", label: "AI interpretation", render: (r) => short(r.interpretation, 160) },
              { key: "impact", label: "Impact", render: (r) => <Badge v={r.impact} tone={r.impact === "high" ? "critical" : r.impact === "medium" ? "warning" : "info"} /> },
              { key: "item_ids", label: "Items", render: (r) => r.item_ids.join(", ") },
              { key: "support", label: "Support", render: (r) => r.support ? <Badge v={`${Math.round(r.support.overlap * 100)} %`} tone={r.support.supported ? "ok" : "warning"} /> : "" },
            ]} />
            {latest.assessment.risk_warnings?.length > 0 && <><h2 style={{ marginTop: 10 }}>Risk warnings (AI)</h2><ul>{latest.assessment.risk_warnings.map((w: string, i: number) => <li key={i}>{w}</li>)}</ul></>}
            {latest.assessment.speculation?.length > 0 && <><h2 style={{ marginTop: 10 }}>Speculation (AI, explicitly uncertain)</h2><ul>{latest.assessment.speculation.map((w: string, i: number) => <li key={i} className="muted">{w}</li>)}</ul></>}
          </>}
        </Card>
        <Card title="Observed · upcoming scheduled events">
          <Table rows={O.upcoming_events} empty="No scheduled events in the next 14 days." cols={[
            { key: "event_at", label: "When", render: (r) => ts(r.event_at) }, { key: "title", label: "Event", render: (r) => short(r.title.replace("Scheduled release: ", ""), 60) },
          ]} />
        </Card>
        <Card title="Observed · external items" span={3} right={<select value={cat} onChange={(e) => setCat(e.target.value)}>{CATS.map((c) => <option key={c} value={c}>{c || "all categories"}</option>)}</select>}>
          <Table rows={O.items} max={40} empty="No items collected yet." cols={[
            { key: "available_at", label: "Available (ingested)", render: (r) => ts(r.available_at) },
            { key: "published_at", label: "Published (claimed)", render: (r) => ts(r.published_at) },
            { key: "source", label: "Source", render: (r) => <span>{r.source} <span className="muted">({r.reliability_tier}, {num(r.reliability, 2)})</span></span> },
            { key: "title", label: "Title", render: (r) => <Ext href={r.url}>{short(r.title, 110)}</Ext> },
            { key: "instruments", label: "Instr.", render: (r) => (r.instruments || []).join(" ") },
            { key: "pit_status", label: "PIT", render: (r) => <Badge v={r.pit_status === "point_in_time" ? "point-in-time" : "prospective only"} tone={r.pit_status === "point_in_time" ? "ok" : "warning"} /> },
            { key: "duplicate_status", label: "Dup", render: (r) => r.duplicate_status === "unique" ? "" : <Badge v={r.duplicate_status} /> },
            { key: "flags", label: "Flags", render: (r) => r.injection_flags?.length ? <Badge v="injection?" /> : "" },
          ]} />
        </Card>
        <Card title="Sources and connector health" span={2}>
          <Table rows={d.sources} cols={[
            { key: "id", label: "Source" }, { key: "category", label: "Category" }, { key: "tier", label: "Tier" },
            { key: "items", label: "Items", align: "right" },
            { key: "age_hours", label: "Freshness", align: "right", render: (r) => r.age_hours == null ? "—" : `${num(r.age_hours, 1)} h` },
            { key: "health", label: "Health", render: (r) => r.health ? <Badge v={r.health.status} /> : <span className="muted">not called</span> },
            { key: "err", label: "Last error", render: (r) => short(r.health?.last_error, 50) },
          ]} />
        </Card>
        <Card title="Observed · regime changes (history)">
          <Table rows={O.regime_changes} empty="No regime changes recorded." cols={[
            { key: "as_of", label: "Bar", render: (r) => ts(r.as_of) }, { key: "symbol", label: "Sym" }, { key: "timeframe", label: "TF" },
            { key: "regime", label: "New regime", render: (r) => <Badge v={r.regime} /> },
          ]} />
        </Card>
      </div>
    </>
  );
}
