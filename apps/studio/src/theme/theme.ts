/** What the user chose. "system" follows the OS light, dark and contrast settings. */
export type ThemePreference = "system" | "dark" | "light" | "contrast";
/** The palette in use, as set on `<html data-theme>`. */
export type ResolvedTheme = "dark" | "light" | "contrast";

export const THEME_PREFERENCES: ThemePreference[] = ["system", "dark", "light", "contrast"];

export const THEME_LABELS: Record<ThemePreference, string> = {
  system: "System",
  dark: "Dark",
  light: "Light",
  contrast: "High contrast",
};

/** The palette a preference means, given the OS settings. */
export function resolveTheme(pref: ThemePreference, osLight: boolean, osContrast: boolean): ResolvedTheme {
  if (pref !== "system") return pref;
  if (osContrast) return "contrast";
  return osLight ? "light" : "dark";
}

/** The next preference in the cycle the activity bar button steps through. */
export function nextTheme(pref: ThemePreference): ThemePreference {
  return THEME_PREFERENCES[(THEME_PREFERENCES.indexOf(pref) + 1) % THEME_PREFERENCES.length];
}

/** Monaco's built-in theme for a palette. */
export function monacoTheme(theme: ResolvedTheme): string {
  return theme === "light" ? "vs" : theme === "contrast" ? "hc-black" : "vs-dark";
}

let current: ResolvedTheme = "dark";
const listeners = new Set<(theme: ResolvedTheme) => void>();

/** The palette in use now. */
export function currentTheme(): ResolvedTheme {
  return current;
}

/** Set the palette on the page and tell the editors and terminal. */
export function applyTheme(theme: ResolvedTheme): void {
  if (typeof document !== "undefined") {
    document.documentElement.dataset.theme = theme;
    // The desktop app colours the window buttons with this, and phones their browser bar.
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", readToken("--bg-panel") ?? "");
  }
  if (theme === current) return;
  current = theme;
  for (const listener of listeners) listener(theme);
}

/** Call `listener` on each palette change; returns the unsubscribe function. */
export function onThemeChange(listener: (theme: ResolvedTheme) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** A token's value on the page, such as `--bg-root`, for canvases that cannot use CSS. */
export function readToken(name: string): string | undefined {
  if (typeof document === "undefined") return undefined;
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || undefined;
}
