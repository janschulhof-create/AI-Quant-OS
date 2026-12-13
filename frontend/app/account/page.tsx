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
      <h1>Account</h1>
      <div className="grid">
        <Card title={`Change password · ${s?.username ?? ""} (${s?.role ?? ""})`}>
          <form method="post" onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <input type="password" autoComplete="current-password" placeholder="Current password" value={cur} onChange={(e) => setCur(e.target.value)} required />
            <input type="password" autoComplete="new-password" placeholder="New password (min 12 chars)" value={nw} onChange={(e) => setNw(e.target.value)} required />
            <button className="primary">Change password</button>
            <p className="muted" style={{ fontSize: 12 }}>All your sessions are signed out after the change.</p>
            {msg && <div className="error">{msg}</div>}
          </form>
        </Card>
      </div>
    </>
  );
}
