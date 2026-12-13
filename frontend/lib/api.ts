// Same-origin API client. The session token lives in sessionStorage (cleared when the tab closes) and is sent as a
// bearer header, never as a cookie, so other sites cannot make authenticated requests on the user's behalf.
"use client";

const KEY = "aiq.session";

export type Session = { token: string; username: string; role: "viewer" | "operator" | "admin"; expires_at: string };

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
  if (s) window.sessionStorage.setItem(KEY, JSON.stringify(s));
  else window.sessionStorage.removeItem(KEY);
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export async function api<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const s = getSession();
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (s) headers["Authorization"] = `Bearer ${s.token}`;
  const r = await fetch(path, { ...init, headers: { ...headers, ...(init.headers as any) }, cache: "no-store" });
  if (r.status === 401) {
    setSession(null);
    if (!window.location.pathname.startsWith("/login")) window.location.href = "/login/";
    throw new ApiError(401, "session expired");
  }
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new ApiError(r.status, typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail));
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
