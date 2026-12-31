"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { getSession, logout, type Session } from "@/lib/api";
import { loginUrl } from "@/lib/next";
import { applyTheme, THEME_EVENT } from "@/lib/theme";
import { NET_EVENT } from "@/lib/useApi";

const ICONS: Record<string, string> = {
  home: "M3 11l9-8 9 8M5 10v10h14V10M10 20v-6h4v6",
  globe: "M12 3a9 9 0 100 18 9 9 0 000-18M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18",
  flask: "M9 3h6M10 3v6L4.5 19a1.5 1.5 0 001.3 2h12.4a1.5 1.5 0 001.3-2L14 9V3M7.5 15h9",
  pie: "M12 3v9h9A9 9 0 1112 3M16 3.5A9 9 0 0120.5 8H16z",
  swap: "M4 8h14l-4-4M20 16H6l4 4",
  bolt: "M13 2L4 14h7l-1 8 9-12h-7z",
  shield: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z",
  news: "M4 5h13v14H5a1 1 0 01-1-1zM17 9h3v9a1 1 0 01-2 0M7 9h7M7 12h7M7 15h4",
  agent: "M6 8h12v10H6zM12 8V4M9 12v2M15 12v2M3 12v3M21 12v3",
  pulse: "M3 12h4l3-8 4 16 3-8h4",
  users: "M9 11a3.5 3.5 0 100-7 3.5 3.5 0 000 7M3 20c0-4 3-6 6-6s6 2 6 6M16 4.5a3.5 3.5 0 010 6M18 14.5c2 .8 3 2.7 3 5.5",
  menu: "M4 7h16M4 12h16M4 17h16",
  sun: "M12 8a4 4 0 100 8 4 4 0 000-8M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5L19 19M19 5l-1.5 1.5M6.5 17.5L5 19",
  moon: "M20 14A8.5 8.5 0 0110 4a8.5 8.5 0 1010 10",
};
function Icon({ n }: { n: string }) {
  return <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={ICONS[n]} /></svg>;
}

const NAV: [string, [string, string, string][]][] = [
  ["", [["/", "Přehled", "home"], ["/holding/", "Účet 60/40", "globe"]]],
  ["Strategie", [
    ["/strategies/", "Laboratoř strategií", "flask"],
    ["/portfolio/", "Portfolio strategií", "pie"],
    ["/paper/", "Simulované obchody", "swap"],
    ["/live/", "Skutečné obchody", "bolt"],
  ]],
  ["Dohled", [
    ["/risk/", "Riziko a pojistka", "shield"],
    ["/intelligence/", "Zprávy z trhu", "news"],
    ["/agents/", "AI agenti", "agent"],
    ["/operations/", "Provoz systému", "pulse"],
  ]],
];

/** When the data on this page were last refreshed, or that they could not be. */
function Freshness({ path }: { path: string }) {
  const [at, setAt] = useState<string | null>(null);
  const [failed, setFailed] = useState<string[]>([]);
  useEffect(() => {
    setAt(null); setFailed([]);
    const on = (e: Event) => {
      const { path: p, ok } = (e as CustomEvent<{ path: string; ok: boolean | null }>).detail;        // null: no longer shown
      setFailed((f) => ok !== false ? f.filter((x) => x !== p) : f.includes(p) ? f : [...f, p]);
      if (ok) setAt(new Date().toLocaleTimeString("cs-CZ", { hour: "2-digit", minute: "2-digit", second: "2-digit" }));
    };
    window.addEventListener(NET_EVENT, on);
    return () => window.removeEventListener(NET_EVENT, on);
  }, [path]);
  if (failed.length) return <span className="badge bad" role="status">Některá data se nepodařilo obnovit</span>;
  return <span className="muted small fresh">{at ? `Obnoveno ${at}` : ""}</span>;
}

function ThemeButton() {
  const [dark, setDark] = useState(false);
  useEffect(() => {
    applyTheme();
    const read = () => setDark(document.documentElement.dataset.theme === "dark");
    read();
    window.addEventListener(THEME_EVENT, read);
    return () => window.removeEventListener(THEME_EVENT, read);
  }, []);
  const label = dark ? "Zapnout světlý vzhled" : "Zapnout tmavý vzhled";
  return <button className="icon" title={label} aria-label={label} onClick={() => applyTheme(dark ? "light" : "dark")}><Icon n={dark ? "sun" : "moon"} /></button>;
}

export default function Shell({ children }: { children: ReactNode }) {
  const path = usePathname() || "/";
  const router = useRouter();
  const [session, setS] = useState<Session | null>(null);
  const [ready, setReady] = useState(false);
  const [open, setOpen] = useState(false);
  const isLogin = path.startsWith("/login");
  useEffect(() => {
    const s = getSession();
    setS(s);
    setReady(true);
    setOpen(false);
    if (!s && !isLogin) router.replace(loginUrl());
  }, [path, isLogin, router]);
  useEffect(() => {
    if (!open) return;
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [open]);
  if (isLogin) return <>{children}</>;
  if (!ready || !session) return <div className="muted pad">Ověřuji přihlášení…</div>;
  const groups = session.role === "admin" ? [...NAV, ["Správa", [["/admin/", "Uživatelé a záznamy", "users"]]] as typeof NAV[number]] : NAV;
  return (
    <div className={`shell${open ? " open" : ""}`}>
      <aside id="menu">
        <div className="brand">AI Quant OS</div>
        <nav aria-label="Hlavní menu">
          {groups.map(([g, items]) => (
            <div key={g}>
              {g && <div className="group">{g}</div>}
              {items.map(([href, label, icon]) => {
                const on = href === "/" ? path === "/" : path.startsWith(href);
                return <Link key={href} href={href} className={on ? "active" : ""} aria-current={on ? "page" : undefined}
                  onClick={() => setOpen(false)}><Icon n={icon} />{label}</Link>;
              })}
            </div>
          ))}
        </nav>
        <div className="who">
          <Link href="/account/" title="Změnit heslo">{session.username}</Link>
          <button className="link" onClick={() => logout()}>Odhlásit</button>
        </div>
      </aside>
      <div className="scrim" onClick={() => setOpen(false)} />
      <main>
        <div className="wrap">
          <div className="topbar">
            <button className="icon menu" aria-label="Otevřít menu" aria-expanded={open} aria-controls="menu" onClick={() => setOpen(true)}><Icon n="menu" /></button>
            <span className="badge info">Simulace, bez skutečných peněz</span>
            <span className="grow" />
            <Freshness path={path} />
            <ThemeButton />
          </div>
          {children}
          <p className="muted small" style={{ margin: "32px 0 0" }}>Obchody jsou jen vypočtené na skutečných tržních cenách. Skutečné obchodování
            i plná autonomie jsou vypnuté. Když se neobchoduje, je to platný výsledek.</p>
        </div>
      </main>
    </div>
  );
}
