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
      <h1>AI Agents</h1>
      <div className="stats">
        <Stat label="AI availability" value={<Badge v={d.ai.state} />} sub={short(d.ai.reason, 70)} />
        <Stat label="Spend today" value={usd(d.ai.spent_today_usd, 4)} sub={`cap ${usd(d.ai.daily_cap_usd)}`} />
        <Stat label="Spend this month" value={usd(d.ai.spent_month_usd, 4)} sub={`cap ${usd(d.ai.monthly_cap_usd)}`} />
        <Stat label="Queued / running tasks" value={num((d.queue || []).reduce((a: number, q: any) => a + q.count, 0), 0)} />
      </div>
      <div className="grid">
        <Card title="Agent roster" span={3}>
          <Table rows={defs} cols={[
            { key: "name", label: "Agent" },
            { key: "tier", label: "Tier", render: (r) => r.llm?.tier || r.tier },
            { key: "tools", label: "Granted tools", render: (r) => short((r.tools || []).join(", "), 70) },
            { key: "status", label: "Status", render: (r) => r.st ? <Badge v={r.st.status} /> : <span className="muted">no runs</span> },
            { key: "runs", label: "Runs", align: "right", render: (r) => num(r.st?.runs, 0) },
            { key: "failures", label: "Failures", align: "right", render: (r) => num(r.st?.failures, 0) },
            { key: "last", label: "Last finished", render: (r) => ts(r.st?.last_finished_at) },
            { key: "budget", label: "Daily token budget", align: "right", render: (r) => num(r.budget, 0) },
          ]} />
        </Card>
        <Card title={`LLM usage by agent and model · total ${usd(total, 4)}`} span={2}
          right={<div className="tabs">{(["today", "month", "all_time"] as const).map((p) => (
            <button key={p} className={p === period ? "on" : ""} onClick={() => setPeriod(p)}>{p.replace("_", " ")}</button>))}</div>}>
          <Table rows={usage} empty="No LLM calls in this period." cols={[
            { key: "agent", label: "Agent" }, { key: "model", label: "Model" },
            { key: "calls", label: "Calls", align: "right" },
            { key: "input_tokens", label: "Input tok", align: "right", render: (r) => num(r.input_tokens, 0) },
            { key: "output_tokens", label: "Output tok", align: "right", render: (r) => num(r.output_tokens, 0) },
            { key: "cost_usd", label: "Cost", align: "right", render: (r) => usd(r.cost_usd, 4) },
            { key: "avg_latency_ms", label: "Avg latency", align: "right", render: (r) => `${num(r.avg_latency_ms / 1000, 1)} s` },
          ]} />
        </Card>
        <Card title="Task queue">
          <Table rows={d.queue} empty="Queue is empty." cols={[
            { key: "kind", label: "Task" }, { key: "status", label: "Status", render: (r) => <Badge v={r.status} /> },
            { key: "count", label: "Count", align: "right" },
          ]} />
        </Card>
        <Card title="Recent tasks" span={2}>
          <Table rows={d.recent_tasks} max={20} cols={[
            { key: "updated_at", label: "Updated", render: (r) => ts(r.updated_at) },
            { key: "kind", label: "Task" }, { key: "status", label: "Status", render: (r) => <Badge v={r.status} /> },
            { key: "attempts", label: "Attempts", align: "right" },
            { key: "error", label: "Error", render: (r) => short(r.error, 60) },
          ]} />
        </Card>
        <Card title="LLM errors">
          <Table rows={d.errors} empty="No LLM errors." cols={[
            { key: "ts", label: "Time", render: (r) => ts(r.ts) }, { key: "agent", label: "Agent" },
            { key: "status", label: "Status", render: (r) => <Badge v={r.status} /> },
          ]} />
        </Card>
      </div>
    </>
  );
}
