/** The page to open after sign-in. Only this app's own pages: a crafted link must never lead elsewhere. */
export function safeNext(path: string | null): string {
  const own = path && (/^\/[a-z]+\/$/.test(path) || /^\/strategies\/detail\/\?id=[\w.~%:-]{1,200}$/.test(path));
  return own && path !== "/login/" ? path : "/";
}

/** The sign-in page, remembering the page the person is on now. */
export function loginUrl(): string {
  const { pathname, search } = window.location;
  const next = safeNext((pathname.endsWith("/") ? pathname : `${pathname}/`) + (pathname.startsWith("/strategies/detail") ? search : ""));
  return next === "/" ? "/login/" : `/login/?next=${encodeURIComponent(next)}`;
}
