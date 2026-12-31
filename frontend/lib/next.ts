/** The page to open after sign-in. Only this app's own top-level pages: a crafted link must never lead elsewhere. */
export function safeNext(path: string | null): string {
  return path && /^\/[a-z]+\/$/.test(path) && path !== "/login/" ? path : "/";
}

export function loginUrl(path: string): string {
  const next = safeNext(path.endsWith("/") ? path : `${path}/`);
  return next === "/" ? "/login/" : `/login/?next=${encodeURIComponent(next)}`;
}
