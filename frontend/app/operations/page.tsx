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
  const guardianRows = Object.values(merged).map((c: any) => ({ ...c, origin: c.name in live ? "teď" : "poslední běh" }));
  return (
    <>
      <h1>Provoz systému</h1>
      <div className="stats">
        <Stat label="Zdraví systému" value={<Badge v={d.health.healthy ? "ok" : "FAILED"} />}
          sub={Object.entries(d.health.checks).map(([k, v]) => `${k}: ${v}`).join(" · ")} />
        <Stat label="Evidence pokusů" value={<Badge v={A.experiment_ledger.intact ? "ok" : "FAILED"} />} sub={`${A.experiment_ledger.records} záznamů, posloupnost ${A.experiment_ledger.intact ? "souhlasí" : "NESOUHLASÍ"}`} />
        <Stat label="Záznam přístupů" value={<Badge v={A.api_audit.intact ? "ok" : "FAILED"} />} sub={`${A.api_audit.records} záznamů, posloupnost ${A.api_audit.intact ? "souhlasí" : "NESOUHLASÍ"}`} />
        <Stat label="Přístupy k zapečetěným datům" value={num(A.holdout_accesses, 0)} sub="během výzkumu musí být 0" />
      </div>
      <div className="grid">
        <Card title="Hlídač systému" span={3}>
          <p className="muted" style={{ fontSize: 12 }}>
            Teď: <Badge v={G.live?.overall} /> · poslední úplná kontrola: <Badge v={last?.overall} /> {last ? `${ts(last.ts)} (${last.source})` : "nikdy"}
            {last?.actions?.length ? ` · oprava: ${last.actions.map((a: any) => `${a.action} ${a.result}`).join(", ")}` : ""}
          </p>
          <Table max={20} rows={guardianRows} cols={[
            { key: "name", label: "Kontrola" }, { key: "status", label: "Stav", render: (r) => <Badge v={r.status} /> },
            { key: "summary", label: "Shrnutí", render: (r) => short(r.summary, 160) }, { key: "origin", label: "Zdroj" },
          ]} />
        </Card>
        <Card title="Stáří tržních dat">
          <Table rows={d.data_freshness.paper_venue} empty="Zatím žádná data." cols={[
            { key: "symbol", label: "Symbol" }, { key: "last_bar", label: "Poslední svíčka", render: (r) => ts(r.last_bar) },
            { key: "age_seconds", label: "Stáří", align: "right", render: (r) => r.age_seconds == null ? "—" : `${num(r.age_seconds / 3600, 1)} h` },
          ]} />
          <p className="muted" style={{ fontSize: 12 }}>Nejvyšší povolené stáří: {Object.entries(maxAge).map(([k, v]) => `${k} ${num((v as number) / 3600, 1)} h`).join(" · ")}</p>
        </Card>
        <Card title="Zdroje pro výzkum" span={2}>
          <Table rows={d.connectors} cols={[
            { key: "provider", label: "Zdroj" }, { key: "status", label: "Stav", render: (r) => <Badge v={r.status} /> },
            { key: "calls", label: "Volání", align: "right" }, { key: "failures", label: "Selhání", align: "right" },
            { key: "last_ok_at", label: "Naposledy v pořádku", render: (r) => ts(r.last_ok_at) }, { key: "last_error", label: "Poslední chyba", render: (r) => short(r.last_error, 60) },
          ]} />
        </Card>
        <Card title="Stav úloh" span={1}>
          <Table rows={d.tasks} cols={[
            { key: "kind", label: "Úloha" }, { key: "status", label: "Stav", render: (r) => <Badge v={r.status} /> }, { key: "count", label: "Počet", align: "right" },
          ]} />
        </Card>
        <Card title="Naplánované úlohy" span={2}>
          <Table rows={d.upcoming} empty="Nic není naplánováno." cols={[
            { key: "not_before", label: "Nejdříve", render: (r) => ts(r.not_before) }, { key: "kind", label: "Úloha" },
            { key: "attempts", label: "Pokusy", align: "right" },
          ]} />
        </Card>
        <Card title="Selhání" span={3}>
          <Table rows={d.failures} empty="Žádná úloha neselhala." cols={[
            { key: "updated_at", label: "Čas", render: (r) => ts(r.updated_at) }, { key: "kind", label: "Úloha" },
            { key: "attempts", label: "Pokusy", align: "right" }, { key: "error", label: "Chyba", render: (r) => short(r.error, 140) },
          ]} />
        </Card>
        <Card title="Změny stavu strategií" span={3}>
          <Table rows={A.lifecycle_transitions} max={20} cols={[
            { key: "ts", label: "Čas", render: (r) => ts(r.ts) }, { key: "strategy_id", label: "Strategie" },
            { key: "to_state", label: "Do", render: (r) => <Badge v={r.to_state} /> }, { key: "actor", label: "Kdo" },
          ]} />
        </Card>
        <Card title="Poslední akce v přehledu" span={3}>
          <Table rows={A.api_events} max={20} empty="Záznam vidí jen správce." cols={[
            { key: "ts", label: "Čas", render: (r) => ts(r.ts) }, { key: "username", label: "Uživatel" },
            { key: "action", label: "Akce" }, { key: "outcome", label: "Výsledek", render: (r) => <Badge v={r.outcome} /> },
          ]} />
        </Card>
      </div>
    </>
  );
}
