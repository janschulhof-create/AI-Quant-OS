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

const CATN: Record<string, string> = { "": "Všechny kategorie", crypto_news: "Krypto", news: "Zprávy", macro: "Ekonomika", calendar: "Kalendář", regulatory: "Regulace", exchange_incident: "Výpadky burz", sentiment: "Nálada" };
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
      <h1>Zprávy z trhu</h1>
      <p className="lead">Slouží jen k výzkumu a varování. Na základě zpráv se nikdy neobchoduje.</p>
      <div className="stats">
        <Stat label="Strach a chamtivost (naměřeno)" value={fg ? num(fg.context?.values?.fear_greed, 0) : "—"} sub={fg ? `${fg.context?.values?.classification} · ${ts(fg.available_at)}` : "zatím nic"} />
        <Stat label="Nálada podle AI (výklad)" value={latest ? num(latest.sentiment, 2) : "—"}
          sub={latest ? `nejistota ${pct(latest.uncertainty, 0)} · ${latest.assessment?.regime_view}` : "zatím žádný výklad"} />
        <Stat label="Závažná upozornění" value={num(highWarn.length, 0)} />
        <Stat label="Zdroje s daty" value={`${d.sources.filter((s: any) => s.items > 0).length} / ${d.sources.length}`} />
      </div>
      <div className="grid">
        <Card title="Naměřeno: stav trhu z ověřených dat" span={3}>
          <Table rows={O.conditions} empty="Zatím nespočítáno." cols={[
            { key: "symbol", label: "Symbol" }, { key: "timeframe", label: "Interval" },
            { key: "regime", label: "Režim trhu", render: (r) => <Badge v={r.regime} /> },
            { key: "as_of", label: "Poslední svíčka", render: (r) => ts(r.as_of) },
            { key: "age", label: "Stáří dat", align: "right", render: (r) => `${num(r.metrics?.data_age_hours, 1)} h` },
            { key: "vol", label: "Roční kolísání", align: "right", render: (r) => pct(r.metrics?.realized_vol_ann, 0) },
            { key: "volp", label: "Kolísání proti roku", align: "right", render: (r) => pct(r.metrics?.vol_percentile_1y, 0) },
            { key: "vr", label: "Objem proti mediánu", align: "right", render: (r) => `${num(r.metrics?.volume_ratio, 2)}×` },
            { key: "ilq", label: "Nelikvidita proti roku", align: "right", render: (r) => pct(r.metrics?.illiquidity_percentile_1y, 0) },
            { key: "dd", label: "Pod ročním maximem", align: "right", render: (r) => pct(r.metrics?.drawdown_from_1y_high, 0) },
            { key: "w", label: "Upozornění", render: (r) => (r.warnings || []).map((w: any, i: number) => <span key={i} style={{ marginRight: 4 }}><Badge v={`${w.severity} ${w.kind}`} tone={w.severity === "high" ? "critical" : "warning"} /></span>) },
          ]} />
          <p className="muted" style={{ fontSize: 12 }}>{d.policy.point_in_time}.</p>
        </Card>
        <Card title="Výklad AI" span={2}>
          {!latest ? <p className="muted">Zatím žádný výklad AI{A[0] ? ` (poslední běh: ${A[0].status}${A[0].assessment?.reason ? `, ${A[0].assessment.reason}` : ""})` : ""}.</p> : <>
            <p className="muted" style={{ fontSize: 12 }}>{d.ai.label} · model {latest.model} · období {ts(latest.window_start)} → {ts(latest.window_end)} · {latest.item_ids.length} položek</p>
            <p>{latest.assessment.summary}</p>
            {latest.assessment.possible_prompt_injection && <div className="error">Agent našel ve zprávách možný pokus o podvržení pokynů.</div>}
            {(latest.assessment.unsupported_events?.length > 0 || latest.assessment.uncited_numbers?.length > 0) && <div className="error">
              Kontrola tvrzení: bez opory ve zdrojích a proto skryto: {latest.assessment.unsupported_events?.length || 0}
              {latest.assessment.uncited_numbers?.length > 0 ? `; čísla bez zdroje ve shrnutí: ${latest.assessment.uncited_numbers.join(", ")}` : ""}.</div>}
            <Table rows={latest.assessment.key_events} cols={[
              { key: "fact", label: "Uvedený fakt", render: (r) => short(r.fact, 160) },
              { key: "interpretation", label: "Výklad AI", render: (r) => short(r.interpretation, 160) },
              { key: "impact", label: "Dopad", render: (r) => <Badge v={r.impact} tone={r.impact === "high" ? "critical" : r.impact === "medium" ? "warning" : "info"} /> },
              { key: "item_ids", label: "Položky", render: (r) => r.item_ids.join(", ") },
              { key: "support", label: "Opora ve zdroji", render: (r) => r.support ? <Badge v={`${Math.round(r.support.overlap * 100)} %`} tone={r.support.supported ? "ok" : "warning"} /> : "" },
            ]} />
            {latest.assessment.risk_warnings?.length > 0 && <><h2 style={{ marginTop: 10 }}>Rizika podle AI</h2><ul>{latest.assessment.risk_warnings.map((w: string, i: number) => <li key={i}>{w}</li>)}</ul></>}
            {latest.assessment.speculation?.length > 0 && <><h2 style={{ marginTop: 10 }}>Domněnky AI (nejisté)</h2><ul>{latest.assessment.speculation.map((w: string, i: number) => <li key={i} className="muted">{w}</li>)}</ul></>}
          </>}
        </Card>
        <Card title="Plánované události">
          <Table rows={O.upcoming_events} empty="V příštích 14 dnech nic není." cols={[
            { key: "event_at", label: "Kdy", render: (r) => ts(r.event_at) }, { key: "title", label: "Událost", render: (r) => short(r.title.replace("Scheduled release: ", ""), 60) },
          ]} />
        </Card>
        <Card title="Zprávy ze zdrojů" span={3} right={<select aria-label="Kategorie" value={cat} onChange={(e) => setCat(e.target.value)}>{CATS.map((c) => <option key={c} value={c}>{CATN[c] || c}</option>)}</select>}>
          <Table rows={O.items} max={40} empty="Zatím žádné zprávy." cols={[
            { key: "available_at", label: "Staženo", render: (r) => ts(r.available_at) },
            { key: "published_at", label: "Vydáno podle zdroje", render: (r) => ts(r.published_at) },
            { key: "source", label: "Zdroj", render: (r) => <span>{r.source} <span className="muted">({r.reliability_tier}, {num(r.reliability, 2)})</span></span> },
            { key: "title", label: "Titulek", render: (r) => <Ext href={r.url}>{short(r.title, 110)}</Ext> },
            { key: "instruments", label: "Aktiva", render: (r) => (r.instruments || []).join(" ") },
            { key: "pit_status", label: "Použití", render: (r) => <Badge v={r.pit_status === "point_in_time" ? "i pro minulost" : "jen dopředu"} tone={r.pit_status === "point_in_time" ? "ok" : "warning"} /> },
            { key: "duplicate_status", label: "Duplicita", render: (r) => r.duplicate_status === "unique" ? "" : <Badge v={r.duplicate_status} /> },
            { key: "flags", label: "Příznaky", render: (r) => r.injection_flags?.length ? <Badge v="podvržené pokyny?" /> : "" },
          ]} />
        </Card>
        <Card title="Stav zdrojů" span={2}>
          <Table rows={d.sources} cols={[
            { key: "id", label: "Zdroj" }, { key: "category", label: "Kategorie" }, { key: "tier", label: "Úroveň" },
            { key: "items", label: "Položky", align: "right" },
            { key: "age_hours", label: "Stáří", align: "right", render: (r) => r.age_hours == null ? "—" : `${num(r.age_hours, 1)} h` },
            { key: "health", label: "Stav", render: (r) => r.health ? <Badge v={r.health.status} /> : <span className="muted">zatím nevoláno</span> },
            { key: "err", label: "Poslední chyba", render: (r) => short(r.health?.last_error, 50) },
          ]} />
        </Card>
        <Card title="Změny režimu trhu">
          <Table rows={O.regime_changes} empty="Žádné změny." cols={[
            { key: "as_of", label: "Svíčka", render: (r) => ts(r.as_of) }, { key: "symbol", label: "Symbol" }, { key: "timeframe", label: "Interval" },
            { key: "regime", label: "Nový režim", render: (r) => <Badge v={r.regime} /> },
          ]} />
        </Card>
      </div>
    </>
  );
}
