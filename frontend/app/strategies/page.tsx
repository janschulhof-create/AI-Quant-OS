"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import Table from "@/components/Table";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { num, short, ts } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function Strategies() {
  const { data: d, error, loading } = useApi("/api/strategies", 60000);
  const [tab, setTab] = useState<"registry" | "candidates" | "ai" | "transitions">("registry");
  const router = useRouter();
  if (!d) return <Loading error={error} loading={loading} />;
  const open = (id: string) => router.push(`/strategies/detail/?id=${encodeURIComponent(id)}`);
  return (
    <>
      <h1>Strategy Lab</h1>
      <div className="stats">
        {Object.entries(d.by_state).map(([k, v]) => <Stat key={k} label={k} value={num(v as number, 0)} />)}
        <Stat label="Research candidates" value={num(d.candidates.length, 0)} />
        <Stat label="AI-written strategies" value={num(d.ai_strategies.length, 0)} />
        <Stat label="Champions" value={num(d.champions.length, 0)} />
      </div>
      <div className="tabs">
        {(["registry", "candidates", "ai", "transitions"] as const).map((t) => (
          <button key={t} className={t === tab ? "on" : ""} onClick={() => setTab(t)}>{t}</button>))}
      </div>
      <div className="grid">
        <Card span={3}>
          {tab === "registry" && <Table rows={d.strategies} onRow={(r) => open(r.id)} empty="No strategies registered." cols={[
            { key: "id", label: "Strategy" }, { key: "family", label: "Family" },
            { key: "state", label: "State", render: (r) => <Badge v={r.state} /> },
            { key: "research_source", label: "Source", render: (r) => short(r.research_source, 40) },
            { key: "economic_rationale", label: "Rationale", render: (r) => short(r.economic_rationale, 90) },
            { key: "created_at", label: "Created", render: (r) => ts(r.created_at) },
          ]} />}
          {tab === "candidates" && <Table rows={d.candidates} onRow={(r) => open(r.strategy_id)} cols={[
            { key: "fingerprint", label: "Candidate", render: (r) => short(r.fingerprint, 18) },
            { key: "strategy_id", label: "Strategy" },
            { key: "status", label: "Status", render: (r) => <Badge v={r.status} /> },
            { key: "spec", label: "Spec", render: (r) => short(r.spec, 80) },
            { key: "verdict", label: "Verdict", render: (r) => r.verdict ? <Badge v={r.verdict} /> : "—" },
            { key: "failed_hard", label: "Hard failures", render: (r) => short(r.failed_hard, 60) },
            { key: "updated_at", label: "Updated", render: (r) => ts(r.updated_at) },
          ]} />}
          {tab === "ai" && <Table rows={d.ai_strategies} onRow={(r) => open(r.strategy_id || r.id)} empty="No AI-written strategies." cols={[
            { key: "id", label: "AI strategy" }, { key: "family", label: "Family" },
            { key: "status", label: "Status", render: (r) => <Badge v={r.status} /> },
            { key: "verdict", label: "Verdict", render: (r) => r.verdict ? <Badge v={r.verdict} /> : "—" },
            { key: "pass_fraction", label: "Checks passed", align: "right", render: (r) => r.pass_fraction == null ? "—" : `${Math.round(r.pass_fraction * 100)} %` },
            { key: "failed_hard", label: "Hard failures", render: (r) => short(r.failed_hard, 60) },
            { key: "updated_at", label: "Updated", render: (r) => ts(r.updated_at) },
          ]} />}
          {tab === "transitions" && <Table rows={d.transitions} cols={[
            { key: "ts", label: "Time", render: (r) => ts(r.ts) },
            { key: "strategy_id", label: "Strategy" },
            { key: "from_state", label: "From", render: (r) => <Badge v={r.from_state} /> },
            { key: "to_state", label: "To", render: (r) => <Badge v={r.to_state} /> },
            { key: "actor", label: "Actor" }, { key: "reason", label: "Reason", render: (r) => short(r.reason, 80) },
          ]} />}
        </Card>
      </div>
    </>
  );
}
