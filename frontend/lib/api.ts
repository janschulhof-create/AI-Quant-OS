// Same-origin API client. The session token is an HttpOnly, SameSite=Strict cookie that page scripts cannot read;
// sessionStorage only keeps the display identity (username, role, expiry). State-changing requests send the
// double-submit CSRF token from the (readable) aiq_csrf cookie.
"use client";
import { loginUrl } from "./next";

const KEY = "aiq.identity";

export type Session = { username: string; role: "viewer" | "operator" | "admin"; expires_at: string };

export function getSession(): Session | null {
  if (typeof window === "undefined") return null;
  try {
    const s = JSON.parse(window.sessionStorage.getItem(KEY) || "null") as Session | null;
    if (!s || new Date(s.expires_at).getTime() <= Date.now()) return null;
    return s;
  } catch {
    return null;
  }
}

export function setSession(s: Session | null) {
  if (s) window.sessionStorage.setItem(KEY, JSON.stringify({ username: s.username, role: s.role, expires_at: s.expires_at }));
  else window.sessionStorage.removeItem(KEY);
}

function csrf(): string {
  const m = document.cookie.match(/(?:^|;\s*)aiq_csrf=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : "";
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export async function api<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method || "GET").toUpperCase();
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (method !== "GET") headers["X-CSRF-Token"] = csrf();
  const r = await fetch(path, { ...init, method, headers, credentials: "same-origin", cache: "no-store" });
  if (r.status === 401 && !path.endsWith("/auth/login")) {
    setSession(null);
    if (!window.location.pathname.startsWith("/login")) window.location.href = loginUrl(window.location.pathname);
    throw new ApiError(401, "session expired");
  }
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new ApiError(r.status, typeof body.detail === "string" ? body.detail : "request failed");
  return body as T;
}

export async function login(username: string, password: string): Promise<Session> {
  const s = await api<Session>("/api/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
  setSession(s);
  return s;
}

export async function logout() {
  try {
    await api("/api/auth/logout", { method: "POST" });
  } finally {
    setSession(null);
    window.location.href = "/login/";
  }
}
