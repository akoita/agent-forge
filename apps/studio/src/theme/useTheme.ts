import { useEffect, useState } from "react";
import { applyTheme, resolveTheme, type ResolvedTheme, type ThemePreference } from "./theme";

function useMediaQuery(query: string): boolean {
  const get = () => typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(query).matches;
  const [matches, setMatches] = useState(get);
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const media = window.matchMedia(query);
    const onChange = () => setMatches(media.matches);
    onChange();
    media.addEventListener?.("change", onChange);
    return () => media.removeEventListener?.("change", onChange);
  }, [query]);
  return matches;
}

/** Apply the palette for `preference`, following the OS while it is "system". */
export function useTheme(preference: ThemePreference, apply = true): ResolvedTheme {
  const osLight = useMediaQuery("(prefers-color-scheme: light)");
  const osContrast = useMediaQuery("(prefers-contrast: more)");
  const resolved = resolveTheme(preference, osLight, osContrast);
  useEffect(() => {
    // Background projects keep their state but leave the page's palette alone.
    if (apply) applyTheme(resolved);
  }, [apply, resolved]);
  return resolved;
}
