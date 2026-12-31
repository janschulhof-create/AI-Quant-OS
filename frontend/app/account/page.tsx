"use client";
import { useState } from "react";
import { Card } from "@/components/ui";
import { api, getSession, setSession } from "@/lib/api";

export default function Account() {
  const s = getSession();
  const [cur, setCur] = useState("");
  const [nw, setNw] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  async function submit(e: React.FormEvent) {
    e.preventDefault(); setMsg(null);
    try {
      await api("/api/auth/password", { method: "POST", body: JSON.stringify({ current_password: cur, new_password: nw }) });
      setSession(null);
      window.location.href = "/login/";
    } catch (ex: any) { setMsg(ex.message); } finally { setCur(""); setNw(""); }
  }
  return (
    <>
      <h1>Můj účet</h1>
      <div className="grid">
        <Card title={`Změna hesla, ${s?.username ?? ""} (${s?.role ?? ""})`}>
          <form method="post" onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <input type="password" autoComplete="current-password" aria-label="Současné heslo" placeholder="Současné heslo" value={cur} onChange={(e) => setCur(e.target.value)} required />
            <input type="password" autoComplete="new-password" aria-label="Nové heslo" placeholder="Nové heslo (aspoň 12 znaků)" value={nw} onChange={(e) => setNw(e.target.value)} required />
            <button className="primary">Změnit heslo</button>
            <p className="muted" style={{ fontSize: 12 }}>Po změně se všude odhlásíš.</p>
            {msg && <div className="error">{msg}</div>}
          </form>
        </Card>
      </div>
    </>
  );
}
