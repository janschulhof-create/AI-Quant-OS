"use client";
import Link from "next/link";
import Table from "@/components/Table";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { num, short, ts, usd } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function Paper() {
  const { data: d, error, loading } = useApi("/api/trading/paper", 20000);
  if (!d) return <Loading error={error} loading={loading} />;
  return (
    <>
      <h1>Simulované obchody</h1>
      <p className="lead">Obchody strategií na simulované burze se skutečnými cenami. Účet 60/40 má <Link href="/holding/">vlastní stránku</Link>. Prostředí: {d.environment}.</p>
      <div className="stats">
        <Stat label="Účet" value={d.account} /><Stat label="Hotovost" value={usd(d.cash)} />
        <Stat label="Zapojené strategie" value={num(d.enrollments.length, 0)} />
        <Stat label="Pojistka obchodování" value={<Badge v={d.kill_switch} />} />
      </div>
      <div className="grid">
        <Card title="Zapojené strategie" span={3}>
          <Table rows={d.enrollments} empty="Žádná strategie neprošla ověřením, proto se neobchoduje. Účet 60/40 má vlastní stránku." cols={[
            { key: "strategy_id", label: "Strategie" }, { key: "symbol", label: "Symbol" }, { key: "timeframe", label: "Interval" },
            { key: "status", label: "Stav", render: (r) => <Badge v={r.status} /> },
            { key: "weight", label: "Podíl", align: "right", render: (r) => num(r.weight, 3) },
            { key: "period_start", label: "Sledováno od", render: (r) => ts(r.period_start) },
            { key: "last_decision_ts", label: "Poslední rozhodnutí", render: (r) => ts(r.last_decision_ts) },
            { key: "status_reason", label: "Důvod", render: (r) => short(r.status_reason, 60) },
          ]} />
        </Card>
        <Card title="Příkazy" span={2}>
          <Table rows={d.orders} empty="Žádné příkazy." cols={[
            { key: "created_at", label: "Vytvořeno", render: (r) => ts(r.created_at) }, { key: "strategy_id", label: "Strategie" },
            { key: "symbol", label: "Symbol" }, { key: "side", label: "Směr" }, { key: "type", label: "Typ" },
            { key: "quantity", label: "Množství", align: "right", render: (r) => num(r.quantity, 6) },
            { key: "avg_price", label: "Průměrná cena", align: "right", render: (r) => usd(r.avg_price) },
            { key: "status", label: "Stav", render: (r) => <Badge v={r.status} /> },
            { key: "purpose", label: "Účel" },
          ]} />
        </Card>
        <Card title="Zůstatky na simulované burze">
          <Table rows={d.venue_balances} cols={[
            { key: "asset", label: "Aktivum" }, { key: "free", label: "Volné", align: "right", render: (r) => num(r.free, 6) },
            { key: "locked", label: "Vázané", align: "right", render: (r) => num(r.locked, 6) },
          ]} />
        </Card>
        <Card title="Obchody" span={2}>
          <Table rows={d.fills} empty="Žádné obchody." cols={[
            { key: "ts", label: "Čas", render: (r) => ts(r.ts) }, { key: "strategy_id", label: "Strategie" },
            { key: "symbol", label: "Symbol" }, { key: "side", label: "Směr" },
            { key: "qty", label: "Množství", align: "right", render: (r) => num(r.qty, 6) },
            { key: "price", label: "Cena", align: "right", render: (r) => usd(r.price) },
            { key: "fee", label: "Poplatek", align: "right", render: (r) => usd(r.fee, 4) },
          ]} />
        </Card>
        <Card title="Kontroly shody a incidenty">
          <Table rows={d.reconciliation} empty="Žádné události." cols={[
            { key: "ts", label: "Čas", render: (r) => ts(r.ts) }, { key: "kind", label: "Událost" },
            { key: "severity", label: "Závažnost", render: (r) => <Badge v={r.severity} /> },
          ]} />
        </Card>
        <Card title="Události provádění" span={3}>
          <Table rows={d.events} max={30} empty="Žádné události." cols={[
            { key: "ts", label: "Čas", render: (r) => ts(r.ts) }, { key: "kind", label: "Událost" },
            { key: "severity", label: "Závažnost", render: (r) => <Badge v={r.severity} /> },
            { key: "client_order_id", label: "Příkaz", render: (r) => short(r.client_order_id, 14) },
            { key: "detail", label: "Podrobnosti", render: (r) => short(r.detail, 120) },
          ]} />
        </Card>
      </div>
    </>
  );
}
