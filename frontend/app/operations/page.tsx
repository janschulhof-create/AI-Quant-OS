"use client";
import Table from "@/components/Table";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { num, short, ts } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function Operations() {
  const { data: d, error, loading } = useApi("/api/operations", 30000);
  if (!d) return <Loading error={error} loading={loading} />;
  const A = d.audit;
  const maxAge = d.data_freshness.max_age_seconds || {};
  const G = d.guardian || {};
  const live = G.live?.checks || {};
  const last = G.last_run;
  // live (fast) checks override the recorded run for the checks they cover; the rest come from the last full run
  const merged: Record<string, any> = { ...(last?.checks || {}), ...live };
  const guardianRows = Object.values(merged).map((c: any) => ({ ...c, origin: c.name in live ? "live" : "last run" }));
  return (
    <>
      <h1>Operations</h1>
      <div className="stats">
        <Stat label="System health" value={<Badge v={d.health.healthy ? "ok" : "FAILED"} />}
          sub={Object.entries(d.health.checks).map(([k, v]) => `${k}: ${v}`).join(" · ")} />
        <Stat label="Experiment ledger" value={<Badge v={A.experiment_ledger.intact ? "ok" : "FAILED"} />} sub={`${A.experiment_ledger.records} records, hash chain`} />
        <Stat label="API audit log" value={<Badge v={A.api_audit.intact ? "ok" : "FAILED"} />} sub={`${A.api_audit.records} records, hash chain`} />
        <Stat label="Holdout accesses" value={num(A.holdout_accesses, 0)} sub="ledgered; 0 during research" />
      </div>
      <div className="grid">
        <Card title="System Guardian (§6.14)" span={3}>
          <p className="muted" style={{ fontSize: 12 }}>
            Live: <Badge v={G.live?.overall} /> · last full run: <Badge v={last?.overall} /> {last ? `${ts(last.ts)} (${last.source})` : "never"}
            {last?.actions?.length ? ` · recovery: ${last.actions.map((a: any) => `${a.action} ${a.result}`).join(", ")}` : ""}
          </p>
          <Table rows={guardianRows} cols={[
            { key: "name", label: "Check" }, { key: "status", label: "Status", render: (r) => <Badge v={r.status} /> },
            { key: "summary", label: "Summary", render: (r) => short(r.summary, 160) }, { key: "origin", label: "Source" },
          ]} />
        </Card>
        <Card title="Market data freshness (paper venue)">
          <Table rows={d.data_freshness.paper_venue} empty="No bars matched yet." cols={[
            { key: "symbol", label: "Symbol" }, { key: "last_bar", label: "Last bar", render: (r) => ts(r.last_bar) },
            { key: "age_seconds", label: "Age", align: "right", render: (r) => r.age_seconds == null ? "—" : `${num(r.age_seconds / 3600, 1)} h` },
          ]} />
          <p className="muted" style={{ fontSize: 12 }}>Max age: {Object.entries(maxAge).map(([k, v]) => `${k} ${num((v as number) / 3600, 1)} h`).join(" · ")}</p>
        </Card>
        <Card title="Research connectors" span={2}>
          <Table rows={d.connectors} cols={[
            { key: "provider", label: "Provider" }, { key: "status", label: "Status", render: (r) => <Badge v={r.status} /> },
            { key: "calls", label: "Calls", align: "right" }, { key: "failures", label: "Failures", align: "right" },
            { key: "last_ok_at", label: "Last OK", render: (r) => ts(r.last_ok_at) }, { key: "last_error", label: "Last error", render: (r) => short(r.last_error, 60) },
          ]} />
        </Card>
        <Card title="Task status" span={1}>
          <Table rows={d.tasks} cols={[
            { key: "kind", label: "Task" }, { key: "status", label: "Status", render: (r) => <Badge v={r.status} /> }, { key: "count", label: "N", align: "right" },
          ]} />
        </Card>
        <Card title="Upcoming scheduled tasks" span={2}>
          <Table rows={d.upcoming} empty="Nothing scheduled." cols={[
            { key: "not_before", label: "Not before", render: (r) => ts(r.not_before) }, { key: "kind", label: "Task" },
            { key: "attempts", label: "Attempts", align: "right" },
          ]} />
        </Card>
        <Card title="Failures" span={3}>
          <Table rows={d.failures} empty="No failed tasks." cols={[
            { key: "updated_at", label: "Time", render: (r) => ts(r.updated_at) }, { key: "kind", label: "Task" },
            { key: "attempts", label: "Attempts", align: "right" }, { key: "error", label: "Error", render: (r) => short(r.error, 140) },
          ]} />
        </Card>
        <Card title="Lifecycle transitions (audit)" span={2}>
          <Table rows={A.lifecycle_transitions} max={20} cols={[
            { key: "ts", label: "Time", render: (r) => ts(r.ts) }, { key: "strategy_id", label: "Strategy" },
            { key: "to_state", label: "To", render: (r) => <Badge v={r.to_state} /> }, { key: "actor", label: "Actor" },
          ]} />
        </Card>
        <Card title="Dashboard audit (latest)">
          <Table rows={A.api_events} max={20} empty="The dashboard audit trail is visible to administrators." cols={[
            { key: "ts", label: "Time", render: (r) => ts(r.ts) }, { key: "username", label: "User" },
            { key: "action", label: "Action" }, { key: "outcome", label: "Outcome", render: (r) => <Badge v={r.outcome} /> },
          ]} />
        </Card>
      </div>
    </>
  );
}
