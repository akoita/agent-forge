import { useEffect, useState } from "react";

/** How often Studio checks whether the bridge now serves a newer UI build. */
const CHECK_INTERVAL_MS = 60_000;

const ENTRY_RE = /\/assets\/index-[\w-]+\.js/;

/** The hashed entry script this page loaded, or "" in development and tests. */
export function loadedEntryScript(doc: Document = document): string {
  for (const script of Array.from(doc.querySelectorAll<HTMLScriptElement>("script[src]"))) {
    const match = ENTRY_RE.exec(script.getAttribute("src") ?? "");
    if (match) return match[0];
  }
  return "";
}

/** The entry script named in the index page the bridge serves now. */
export function servedEntryScript(html: string): string {
  return ENTRY_RE.exec(html)?.[0] ?? "";
}

/**
 * True once the bridge serves a different UI build than the one this page runs.
 *
 * A rebuild while a tab stays open leaves it on assets that no longer exist,
 * so it should say so and offer a reload rather than fail in odd ways.
 */
export function useUiUpdateCheck(): boolean {
  const [stale, setStale] = useState(false);
  useEffect(() => {
    const loaded = loadedEntryScript();
    if (!loaded) return undefined;
    let cancelled = false;
    const check = async () => {
      try {
        const resp = await fetch("/", { cache: "no-store", credentials: "same-origin" });
        if (!resp.ok) return;
        const served = servedEntryScript(await resp.text());
        if (!cancelled && served && served !== loaded) setStale(true);
      } catch {
        // The bridge may be restarting; the next check tries again.
      }
    };
    const timer = window.setInterval(() => void check(), CHECK_INTERVAL_MS);
    const onFocus = () => void check();
    window.addEventListener("focus", onFocus);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      window.removeEventListener("focus", onFocus);
    };
  }, []);
  return stale;
}
