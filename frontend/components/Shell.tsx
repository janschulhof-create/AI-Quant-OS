"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { getSession, logout, type Session } from "@/lib/api";
import { loginUrl } from "@/lib/next";

const NAV = [
  ["/", "Command Center"],
  ["/agents/", "AI Agents"],
  ["/strategies/", "Strategy Lab"],
  ["/portfolio/", "Portfolio"],
  ["/paper/", "Paper Trading"],
  ["/holding/", "Market Holding"],
  ["/live/", "Live Trading"],
  ["/risk/", "Risk Center"],
  ["/intelligence/", "Market Intelligence"],
  ["/operations/", "Operations"],
] as const;

export default function Shell({ children }: { children: ReactNode }) {
  const path = usePathname() || "/";
  const router = useRouter();
  const [session, setS] = useState<Session | null>(null);
  const [ready, setReady] = useState(false);
  const isLogin = path.startsWith("/login");
  useEffect(() => {
    const s = getSession();
    setS(s);
    setReady(true);
    if (!s && !isLogin) router.replace(loginUrl(path));
  }, [path, isLogin, router]);
  if (isLogin) return <>{children}</>;
  if (!ready || !session) return <div className="muted pad">Checking session…</div>;
  return (
    <div className="shell">
      <aside>
        <div className="brand">AI Quant OS</div>
        <nav>
          {NAV.map(([href, label]) => (
            <Link key={href} href={href} className={(href === "/" ? path === "/" : path.startsWith(href)) ? "active" : ""}>
              {label}
            </Link>
          ))}
          {session.role === "admin" && (
            <Link href="/admin/" className={path.startsWith("/admin") ? "active" : ""}>Administration</Link>
          )}
        </nav>
        <div className="who">
          <div>{session.username}</div>
          <div className="muted">{session.role}</div>
          <Link href="/account/">Account</Link>
          <button className="link" onClick={() => logout()}>Sign out</button>
        </div>
      </aside>
      <main>
        <div className="banner">
          Paper trading runs on a <b>simulated venue</b> with real market data · Live trading is <b>disabled</b> ·
          Full Autonomy Mode is off · NO TRADE is a valid outcome
        </div>
        {children}
      </main>
    </div>
  );
}
