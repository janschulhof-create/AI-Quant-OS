"use client";
import { useState } from "react";
import Table from "@/components/Table";
import { Badge, Card, Loading } from "@/components/ui";
import { api } from "@/lib/api";
import { short, ts } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function Admin() {
  const users = useApi("/api/admin/users", 0);
  const audit = useApi("/api/admin/audit?limit=500", 0);
  const [f, setF] = useState({ username: "", role: "viewer", password: "" });
  const [msg, setMsg] = useState<string | null>(null);
  async function add(e: React.FormEvent) {
    e.preventDefault(); setMsg(null);
    try { await api("/api/admin/users", { method: "POST", body: JSON.stringify(f) }); setMsg(`Uživatel ${f.username} je založený`); setF({ username: "", role: "viewer", password: "" }); users.reload(); audit.reload(); }
    catch (ex: any) { setMsg(ex.message); }
  }
  async function disable(u: string) {
    if (!window.confirm(`Vypnout ${u} a odhlásit ho?`)) return;
    try { await api(`/api/admin/users/${encodeURIComponent(u)}/disable`, { method: "POST" }); users.reload(); audit.reload(); }
    catch (ex: any) { setMsg(ex.message); }
  }
  async function act(path: string, body: object | null, confirm: string) {
    if (!window.confirm(confirm)) return;
    try { await api(path, { method: "POST", body: body ? JSON.stringify(body) : undefined }); users.reload(); audit.reload(); }
    catch (ex: any) { setMsg(ex.message); }
  }
  function resetPw(u: string) {
    const pw = window.prompt(`Nové heslo pro ${u} (aspoň 12 znaků). Uživatel bude odhlášen.`);
    if (pw) act(`/api/admin/users/${encodeURIComponent(u)}/password`, { new_password: pw }, `Změnit heslo uživatele ${u}?`);
  }
  if (!users.data) return <Loading error={users.error} loading={users.loading} />;
  return (
    <>
      <h1>Uživatelé a záznamy</h1>
      <div className="grid">
        <Card title="Uživatelé" span={2}>
          <Table detail={false} rows={users.data.users} cols={[
            { key: "username", label: "Uživatel" }, { key: "role", label: "Role", render: (r) => <Badge v={r.role} /> },
            { key: "active", label: "Aktivní", render: (r) => <Badge v={r.active ? "ACTIVE" : "disabled"} /> },
            { key: "created_at", label: "Vytvořeno", render: (r) => ts(r.created_at) }, { key: "created_by", label: "Kdo" },
            { key: "x", label: "", render: (r) => (
              <div className="row">
                {r.active ? <button className="link" onClick={() => disable(r.username)}>Vypnout</button>
                  : <button className="link" onClick={() => act(`/api/admin/users/${encodeURIComponent(r.username)}/enable`, null, `Zapnout ${r.username}?`)}>Zapnout</button>}
                <select aria-label={`Role uživatele ${r.username}`} value={r.role} onChange={(e) => act(`/api/admin/users/${encodeURIComponent(r.username)}/role`, { role: e.target.value }, `Změnit roli uživatele ${r.username} na ${e.target.value}? Uživatel bude odhlášen.`)}>
                  <option value="viewer">Čtenář</option><option value="operator">Operátor</option><option value="admin">Správce</option>
                </select>
                <button className="link" onClick={() => resetPw(r.username)}>Změnit heslo</button>
              </div>) },
          ]} />
        </Card>
        <Card title="Přidat uživatele">
          <form method="post" onSubmit={add} style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <input aria-label="Jméno" placeholder="Jméno" value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} required />
            <select aria-label="Role" value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })}>
              <option value="viewer">Čtenář (jen čte)</option><option value="operator">Operátor (i zapnutí pojistky)</option><option value="admin">Správce (i uživatelé a záznamy)</option>
            </select>
            <input type="password" autoComplete="new-password" aria-label="První heslo" placeholder="První heslo (aspoň 12 znaků)" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} required />
            <button className="primary">Založit</button>
            {msg && <p className="muted">{msg}</p>}
          </form>
        </Card>
        <Card title={`Záznam akcí${audit.data ? (audit.data.intact ? ", posloupnost souhlasí" : ", POSLOUPNOST NESOUHLASÍ") : ""}`} span={3}>
          {audit.data && <Table rows={audit.data.events} max={50} cols={[
            { key: "ts", label: "Čas", render: (r) => ts(r.ts) }, { key: "username", label: "Uživatel" }, { key: "action", label: "Akce" },
            { key: "outcome", label: "Výsledek", render: (r) => <Badge v={r.outcome} /> }, { key: "detail", label: "Podrobnosti", render: (r) => short(r.detail, 120) },
          ]} />}
        </Card>
      </div>
    </>
  );
}
