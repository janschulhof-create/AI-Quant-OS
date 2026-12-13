"use client";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { usd } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function Live() {
  const { data: d, error, loading } = useApi("/api/trading/live", 60000);
  if (!d) return <Loading error={error} loading={loading} />;
  return (
    <>
      <h1>Live Trading</h1>
      <div className="stats">
        <Stat label="Status" value={<Badge v={d.enabled ? "ENABLED" : "disabled"} />} />
        <Stat label="Live venue available" value={String(d.live_venue_available)} />
        <Stat label="Authorised capital" value={usd(d.authorized_capital_usd ?? 0)} />
      </div>
      <div className="grid">
        <Card title="Why live trading is off" span={3}>
          <p>{d.reason}.</p>
          <p className="muted">Live trading is kept separate from paper trading and needs every required validation stage, a
            live execution venue and an explicit owner authorisation signed with the owner&apos;s key. This dashboard has no
            control that can enable it.</p>
        </Card>
      </div>
    </>
  );
}
