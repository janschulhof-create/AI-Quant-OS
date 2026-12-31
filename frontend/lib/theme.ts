"use client";
export const THEME_EVENT = "aiq:theme";
const KEY = "aiq.theme";

/** The person's own choice, otherwise the setting of their computer. */
export function applyTheme(choice?: "light" | "dark") {
  let t: string | null = choice || null;
  try {
    if (choice) window.localStorage.setItem(KEY, choice);
    else t = window.localStorage.getItem(KEY);
  } catch { /* storage may be blocked: follow the computer */ }
  if (t !== "light" && t !== "dark") t = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  if (document.documentElement.dataset.theme === t) return;
  document.documentElement.dataset.theme = t;
  window.dispatchEvent(new Event(THEME_EVENT));
}

export function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}
