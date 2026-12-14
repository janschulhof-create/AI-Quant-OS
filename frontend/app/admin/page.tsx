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
    try { await api("/api/admin/users", { method: "POST", body: JSON.stringify(f) }); setMsg(`User ${f.username} created`); setF({ username: "", role: "viewer", password: "" }); users.reload(); audit.reload(); }
    catch (ex: any) { setMsg(ex.message); }
  }
  async function disable(u: string) {
    if (!window.confirm(`Disable ${u} and revoke their sessions?`)) return;
    try { await api(`/api/admin/users/${encodeURIComponent(u)}/disable`, { method: "POST" }); users.reload(); audit.reload(); }
    catch (ex: any) { setMsg(ex.message); }
  }
  async function act(path: string, body: object | null, confirm: string) {
    if (!window.confirm(confirm)) return;
    try { await api(path, { method: "POST", body: body ? JSON.stringify(body) : undefined }); users.reload(); audit.reload(); }
    catch (ex: any) { setMsg(ex.message); }
  }
  function resetPw(u: string) {
    const pw = window.prompt(`New password for ${u} (min 12 chars). Their sessions will be revoked.`);
    if (pw) act(`/api/admin/users/${encodeURIComponent(u)}/password`, { new_password: pw }, `Reset password of ${u}?`);
  }
  if (!users.data) return <Loading error={users.error} loading={users.loading} />;
  return (
    <>
      <h1>Administration</h1>
      <div className="grid">
        <Card title="Users" span={2}>
          <Table rows={users.data.users} cols={[
            { key: "username", label: "User" }, { key: "role", label: "Role", render: (r) => <Badge v={r.role} /> },
            { key: "active", label: "Active", render: (r) => <Badge v={r.active ? "ACTIVE" : "disabled"} /> },
            { key: "created_at", label: "Created", render: (r) => ts(r.created_at) }, { key: "created_by", label: "By" },
            { key: "x", label: "", render: (r) => (
              <div className="row">
                {r.active ? <button className="link" onClick={() => disable(r.username)}>Disable</button>
                  : <button className="link" onClick={() => act(`/api/admin/users/${encodeURIComponent(r.username)}/enable`, null, `Enable ${r.username}?`)}>Enable</button>}
                <select value={r.role} onChange={(e) => act(`/api/admin/users/${encodeURIComponent(r.username)}/role`, { role: e.target.value }, `Change role of ${r.username} to ${e.target.value}? Their sessions will be revoked.`)}>
                  <option value="viewer">viewer</option><option value="operator">operator</option><option value="admin">admin</option>
                </select>
                <button className="link" onClick={() => resetPw(r.username)}>Reset password</button>
              </div>) },
          ]} />
        </Card>
        <Card title="Add user">
          <form method="post" onSubmit={add} style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <input placeholder="Username" value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} required />
            <select value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })}>
              <option value="viewer">viewer (read only)</option><option value="operator">operator (+ engage kill switch)</option><option value="admin">admin (+ users, audit)</option>
            </select>
            <input type="password" autoComplete="new-password" placeholder="Initial password (min 12 chars)" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} required />
            <button className="primary">Create</button>
            {msg && <p className="muted">{msg}</p>}
          </form>
        </Card>
        <Card title={`Audit log ${audit.data ? (audit.data.intact ? "· chain intact" : "· CHAIN BROKEN") : ""}`} span={3}>
          {audit.data && <Table rows={audit.data.events} max={50} cols={[
            { key: "ts", label: "Time", render: (r) => ts(r.ts) }, { key: "username", label: "User" }, { key: "action", label: "Action" },
            { key: "outcome", label: "Outcome", render: (r) => <Badge v={r.outcome} /> }, { key: "detail", label: "Detail", render: (r) => short(r.detail, 120) },
          ]} />}
        </Card>
      </div>
    </>
  );
}
