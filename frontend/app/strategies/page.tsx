"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import Table from "@/components/Table";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { cs } from "@/lib/cs";
import { num, short, ts } from "@/lib/format";
import { useApi } from "@/lib/useApi";

const TABS = { registry: "Registr", candidates: "Kandidáti", ai: "Od AI", transitions: "Změny stavu" };

export default function Strategies() {
  const { data: d, error, loading } = useApi("/api/strategies", 60000);
  const [tab, setTab] = useState<"registry" | "candidates" | "ai" | "transitions">("registry");
  const router = useRouter();
  if (!d) return <Loading error={error} loading={loading} />;
  const open = (id: string) => router.push(`/strategies/detail/?id=${encodeURIComponent(id)}`);
  return (
    <>
      <h1>Laboratoř strategií</h1>
      <p className="lead">Každá strategie musí projít přísným ověřením, než smí obchodovat aspoň na papíře. Kliknutím otevřeš podrobnosti.</p>
      <div className="stats">
        {Object.entries(d.by_state).map(([k, v]) => <Stat key={k} label={cs(k)} value={<span title={k}>{num(v as number, 0)}</span>} />)}
        <Stat label="Kandidáti z výzkumu" value={num(d.candidates.length, 0)} />
        <Stat label="Strategie napsané AI" value={num(d.ai_strategies.length, 0)} />
        <Stat label="Hlavní strategie" value={num(d.champions.length, 0)} />
      </div>
      <div className="tabs">
        {(["registry", "candidates", "ai", "transitions"] as const).map((t) => (
          <button key={t} className={t === tab ? "on" : ""} aria-pressed={t === tab} onClick={() => setTab(t)}>{TABS[t]}</button>))}
      </div>
      <div className="grid">
        <Card span={3}>
          {tab === "registry" && <Table rows={d.strategies} onRow={(r) => open(r.id)} empty="Žádná strategie není v registru." cols={[
            { key: "id", label: "Strategie" }, { key: "family", label: "Rodina" },
            { key: "state", label: "Stav", render: (r) => <Badge v={r.state} /> },
            { key: "research_source", label: "Zdroj", render: (r) => short(r.research_source, 40) },
            { key: "economic_rationale", label: "Zdůvodnění", render: (r) => short(r.economic_rationale, 90) },
            { key: "created_at", label: "Vytvořeno", render: (r) => ts(r.created_at) },
          ]} />}
          {tab === "candidates" && <Table rows={d.candidates} onRow={(r) => open(r.strategy_id)} cols={[
            { key: "fingerprint", label: "Kandidát", render: (r) => short(r.fingerprint, 18) },
            { key: "strategy_id", label: "Strategie" },
            { key: "status", label: "Stav", render: (r) => <Badge v={r.status} /> },
            { key: "spec", label: "Zadání", render: (r) => short(r.spec, 80) },
            { key: "verdict", label: "Verdikt", render: (r) => r.verdict ? <Badge v={r.verdict} /> : "—" },
            { key: "failed_hard", label: "Nesplněné podmínky", render: (r) => short(r.failed_hard, 60) },
            { key: "updated_at", label: "Změněno", render: (r) => ts(r.updated_at) },
          ]} />}
          {tab === "ai" && <Table rows={d.ai_strategies} onRow={(r) => open(r.strategy_id || r.id)} empty="Žádné strategie napsané AI." cols={[
            { key: "id", label: "Strategie AI" }, { key: "family", label: "Rodina" },
            { key: "status", label: "Stav", render: (r) => <Badge v={r.status} /> },
            { key: "verdict", label: "Verdikt", render: (r) => r.verdict ? <Badge v={r.verdict} /> : "—" },
            { key: "pass_fraction", label: "Splněné kontroly", align: "right", render: (r) => r.pass_fraction == null ? "—" : `${Math.round(r.pass_fraction * 100)} %` },
            { key: "failed_hard", label: "Nesplněné podmínky", render: (r) => short(r.failed_hard, 60) },
            { key: "updated_at", label: "Změněno", render: (r) => ts(r.updated_at) },
          ]} />}
          {tab === "transitions" && <Table rows={d.transitions} cols={[
            { key: "ts", label: "Čas", render: (r) => ts(r.ts) },
            { key: "strategy_id", label: "Strategie" },
            { key: "from_state", label: "Z", render: (r) => <Badge v={r.from_state} /> },
            { key: "to_state", label: "Do", render: (r) => <Badge v={r.to_state} /> },
            { key: "actor", label: "Kdo" }, { key: "reason", label: "Důvod", render: (r) => short(r.reason, 80) },
          ]} />}
        </Card>
      </div>
    </>
  );
}
