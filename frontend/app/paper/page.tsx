"use client";
import Table from "@/components/Table";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { num, short, ts, usd } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function Paper() {
  const { data: d, error, loading } = useApi("/api/trading/paper", 20000);
  if (!d) return <Loading error={error} loading={loading} />;
  return (
    <>
      <h1>Paper Trading <span className="muted" style={{ fontSize: 13 }}>· {d.environment}</span></h1>
      <div className="stats">
        <Stat label="Account" value={d.account} /><Stat label="Cash" value={usd(d.cash)} />
        <Stat label="Enrolled strategies" value={num(d.enrollments.length, 0)} />
        <Stat label="Kill switch" value={<Badge v={d.kill_switch} />} />
      </div>
      <div className="grid">
        <Card title="Enrolled strategies" span={3}>
          <Table rows={d.enrollments} empty="No strategy has reached PAPER_TRADING; the engine idles with NO TRADE." cols={[
            { key: "strategy_id", label: "Strategy" }, { key: "symbol", label: "Symbol" }, { key: "timeframe", label: "TF" },
            { key: "status", label: "Status", render: (r) => <Badge v={r.status} /> },
            { key: "weight", label: "Weight", align: "right", render: (r) => num(r.weight, 3) },
            { key: "forward_start", label: "Forward since", render: (r) => ts(r.forward_start) },
            { key: "last_decision_ts", label: "Last decision", render: (r) => ts(r.last_decision_ts) },
            { key: "status_reason", label: "Reason", render: (r) => short(r.status_reason, 60) },
          ]} />
        </Card>
        <Card title="Orders" span={2}>
          <Table rows={d.orders} empty="No orders." cols={[
            { key: "created_at", label: "Created", render: (r) => ts(r.created_at) }, { key: "strategy_id", label: "Strategy" },
            { key: "symbol", label: "Symbol" }, { key: "side", label: "Side" }, { key: "type", label: "Type" },
            { key: "quantity", label: "Qty", align: "right", render: (r) => num(r.quantity, 6) },
            { key: "avg_price", label: "Avg price", align: "right", render: (r) => usd(r.avg_price) },
            { key: "status", label: "Status", render: (r) => <Badge v={r.status} /> },
            { key: "purpose", label: "Purpose" },
          ]} />
        </Card>
        <Card title="Venue balances">
          <Table rows={d.venue_balances} cols={[
            { key: "asset", label: "Asset" }, { key: "free", label: "Free", align: "right", render: (r) => num(r.free, 6) },
            { key: "locked", label: "Locked", align: "right", render: (r) => num(r.locked, 6) },
          ]} />
        </Card>
        <Card title="Fills" span={2}>
          <Table rows={d.fills} empty="No fills." cols={[
            { key: "ts", label: "Time", render: (r) => ts(r.ts) }, { key: "strategy_id", label: "Strategy" },
            { key: "symbol", label: "Symbol" }, { key: "side", label: "Side" },
            { key: "qty", label: "Qty", align: "right", render: (r) => num(r.qty, 6) },
            { key: "price", label: "Price", align: "right", render: (r) => usd(r.price) },
            { key: "fee", label: "Fee", align: "right", render: (r) => usd(r.fee, 4) },
          ]} />
        </Card>
        <Card title="Reconciliation & incidents">
          <Table rows={d.reconciliation} empty="No reconciliation events." cols={[
            { key: "ts", label: "Time", render: (r) => ts(r.ts) }, { key: "kind", label: "Event" },
            { key: "severity", label: "Sev", render: (r) => <Badge v={r.severity} /> },
          ]} />
        </Card>
        <Card title="Execution events" span={3}>
          <Table rows={d.events} max={30} empty="No execution events." cols={[
            { key: "ts", label: "Time", render: (r) => ts(r.ts) }, { key: "kind", label: "Event" },
            { key: "severity", label: "Sev", render: (r) => <Badge v={r.severity} /> },
            { key: "client_order_id", label: "Order", render: (r) => short(r.client_order_id, 14) },
            { key: "detail", label: "Detail", render: (r) => short(r.detail, 120) },
          ]} />
        </Card>
      </div>
    </>
  );
}
