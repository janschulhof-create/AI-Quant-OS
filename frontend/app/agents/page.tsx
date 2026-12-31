"use client";
import { useMemo, useState } from "react";
import Table from "@/components/Table";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { num, short, ts, usd } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function Agents() {
  const { data: d, error, loading } = useApi("/api/agents", 30000);
  const [period, setPeriod] = useState<"today" | "month" | "all_time">("month");
  const usage = useMemo(() => (d?.usage || []).filter((u: any) => u.period === period), [d, period]);
  if (!d) return <Loading error={error} loading={loading} />;
  const states: Record<string, any> = Object.fromEntries((d.state || []).map((s: any) => [s.agent, s]));
  const defs = Object.entries(d.definitions || {}).map(([name, v]: [string, any]) => ({
    name, ...v, llm: d.llm_agents?.[name], st: states[name], budget: d.token_budgets?.[name],
  }));
  const total = usage.reduce((a: number, u: any) => a + u.cost_usd, 0);
  return (
    <>
      <h1>AI agenti</h1>
      <div className="stats">
        <Stat label="Dostupnost AI" value={<Badge v={d.ai.state} />} sub={short(d.ai.reason, 70)} />
        <Stat label="Útrata dnes" value={usd(d.ai.spent_today_usd, 4)} sub={`limit ${usd(d.ai.daily_cap_usd)}`} />
        <Stat label="Útrata tento měsíc" value={usd(d.ai.spent_month_usd, 4)} sub={`limit ${usd(d.ai.monthly_cap_usd)}`} />
        <Stat label="Úlohy ve frontě a běžící" value={num((d.queue || []).reduce((a: number, q: any) => a + q.count, 0), 0)} />
      </div>
      <div className="grid">
        <Card title="Seznam agentů" span={3}>
          <Table rows={defs} cols={[
            { key: "name", label: "Agent" },
            { key: "tier", label: "Úroveň", render: (r) => r.llm?.tier || r.tier },
            { key: "tools", label: "Povolené nástroje", render: (r) => short((r.tools || []).join(", "), 70) },
            { key: "status", label: "Stav", render: (r) => r.st ? <Badge v={r.st.status} /> : <span className="muted">zatím neběžel</span> },
            { key: "runs", label: "Běhy", align: "right", render: (r) => num(r.st?.runs, 0) },
            { key: "failures", label: "Selhání", align: "right", render: (r) => num(r.st?.failures, 0) },
            { key: "last", label: "Naposledy dokončeno", render: (r) => ts(r.st?.last_finished_at) },
            { key: "budget", label: "Denní limit tokenů", align: "right", render: (r) => num(r.budget, 0) },
          ]} />
        </Card>
        <Card title={`Využití AI, celkem ${usd(total, 4)}`} span={2}
          right={<div className="tabs">{(["today", "month", "all_time"] as const).map((p) => (
            <button key={p} aria-pressed={p === period} className={p === period ? "on" : ""} onClick={() => setPeriod(p)}>{{ today: "Dnes", month: "Měsíc", all_time: "Vše" }[p]}</button>))}</div>}>
          <Table rows={usage} empty="V tomto období nebylo žádné volání AI." cols={[
            { key: "agent", label: "Agent" }, { key: "model", label: "Model" },
            { key: "calls", label: "Volání", align: "right" },
            { key: "input_tokens", label: "Tokeny vstup", align: "right", render: (r) => num(r.input_tokens, 0) },
            { key: "output_tokens", label: "Tokeny výstup", align: "right", render: (r) => num(r.output_tokens, 0) },
            { key: "cost_usd", label: "Cena", align: "right", render: (r) => usd(r.cost_usd, 4) },
            { key: "avg_latency_ms", label: "Průměrná doba", align: "right", render: (r) => `${num(r.avg_latency_ms / 1000, 1)} s` },
          ]} />
        </Card>
        <Card title="Fronta úloh">
          <Table rows={d.queue} empty="Fronta je prázdná." cols={[
            { key: "kind", label: "Úloha" }, { key: "status", label: "Stav", render: (r) => <Badge v={r.status} /> },
            { key: "count", label: "Počet", align: "right" },
          ]} />
        </Card>
        <Card title="Poslední úlohy" span={2}>
          <Table rows={d.recent_tasks} max={20} cols={[
            { key: "updated_at", label: "Změněno", render: (r) => ts(r.updated_at) },
            { key: "kind", label: "Úloha" }, { key: "status", label: "Stav", render: (r) => <Badge v={r.status} /> },
            { key: "attempts", label: "Pokusy", align: "right" },
            { key: "error", label: "Chyba", render: (r) => short(r.error, 60) },
          ]} />
        </Card>
        <Card title="Chyby volání AI">
          <Table rows={d.errors} empty="Žádné chyby." cols={[
            { key: "ts", label: "Čas", render: (r) => ts(r.ts) }, { key: "agent", label: "Agent" },
            { key: "status", label: "Stav", render: (r) => <Badge v={r.status} /> },
          ]} />
        </Card>
      </div>
    </>
  );
}
