"use client";
import { useState } from "react";
import { login } from "@/lib/api";
import { safeNext } from "@/lib/next";

export default function LoginPage() {
  const [u, setU] = useState("");
  const [p, setP] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      await login(u, p);
      window.location.href = safeNext(new URLSearchParams(window.location.search).get("next"));
    } catch (ex: any) {
      setErr(ex?.message || "login failed");
    } finally {
      setBusy(false);
      setP("");
    }
  }
  return (
    <div className="login card">
      <h1>AI Quant OS</h1>
      <form method="post" onSubmit={submit}>
        <input autoComplete="username" placeholder="Username" value={u} onChange={(e) => setU(e.target.value)} required />
        <input autoComplete="current-password" type="password" placeholder="Password" value={p}
          onChange={(e) => setP(e.target.value)} required />
        <button className="primary" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        {err && <div className="error">{err}</div>}
        <p className="muted" style={{ fontSize: 12 }}>
          Accounts are created by an administrator (<code>aiq user add</code>). Repeated failures lock the account for 15 minutes.
        </p>
      </form>
    </div>
  );
}
