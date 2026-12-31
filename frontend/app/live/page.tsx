"use client";
import { Badge, Card, Loading, Stat } from "@/components/ui";
import { usd } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function Live() {
  const { data: d, error, loading } = useApi("/api/trading/live", 60000);
  if (!d) return <Loading error={error} loading={loading} />;
  return (
    <>
      <h1>Skutečné obchody</h1>
      <div className="stats">
        <Stat label="Stav" value={<Badge v={d.enabled ? "ENABLED" : "disabled"} />} />
        <Stat label="Připojená skutečná burza" value={d.live_venue_available ? "Ano" : "Ne"} />
        <Stat label="Povolený kapitál" value={usd(d.authorized_capital_usd ?? 0)} />
      </div>
      <div className="grid">
        <Card title="Proč je skutečné obchodování vypnuté" span={3}>
          <p>{d.reason}.</p>
          <p className="muted">Skutečné obchodování je oddělené od simulace. Potřebuje splnit všechny stupně ověření, připojenou skutečnou burzu
            a výslovné povolení podepsané klíčem vlastníka. V tomto přehledu není nic, čím by se dalo zapnout.</p>
        </Card>
      </div>
    </>
  );
}
