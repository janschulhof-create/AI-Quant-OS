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
      setErr(ex?.message || "Přihlášení se nepodařilo");
    } finally {
      setBusy(false);
      setP("");
    }
  }
  return (
    <div className="login card">
      <h1>AI Quant OS</h1>
      <form method="post" onSubmit={submit}>
        <input autoComplete="username" aria-label="Jméno" placeholder="Jméno" value={u} onChange={(e) => setU(e.target.value)} required />
        <input autoComplete="current-password" type="password" aria-label="Heslo" placeholder="Heslo" value={p}
          onChange={(e) => setP(e.target.value)} required />
        <button className="primary" disabled={busy}>{busy ? "Přihlašuji…" : "Přihlásit"}</button>
        {err && <div className="error">{err}</div>}
        <p className="muted" style={{ fontSize: 12 }}>
          Účty zakládá správce (<code>aiq user add</code>). Opakované chybné heslo zamkne účet na 15 minut.
        </p>
      </form>
    </div>
  );
}
