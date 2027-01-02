import * as monaco from "monaco-editor";
import { currentTheme, monacoTheme, onThemeChange, readToken, type ResolvedTheme } from "./theme";

let following = false;

/** `#rgb`, `#rrggbb` or `rgb()/rgba()` as the hex Monaco accepts; undefined for anything else. */
export function toMonacoHex(color: string | undefined): string | undefined {
  if (!color) return undefined;
  if (/^#[0-9a-f]{3}$/i.test(color)) return `#${[...color.slice(1)].map((c) => c + c).join("")}`;
  if (/^#([0-9a-f]{6}|[0-9a-f]{8})$/i.test(color)) return color;
  const match = /^rgba?\(([^)]+)\)$/.exec(color);
  if (!match) return undefined;
  const [r, g, b, a = 1] = match[1].split(/[\s,/]+/).filter(Boolean).map(Number);
  const hex = [r, g, b, Math.round(a * 255)].map((n) => n.toString(16).padStart(2, "0")).join("");
  return /^[0-9a-f]{8}$/.test(hex) ? `#${hex}` : undefined;
}

/** Monaco's built-in theme with Studio's own background, diff and comment colours. */
function studioTheme(theme: ResolvedTheme): string {
  const base = monacoTheme(theme);
  // High contrast keeps Monaco's own palette, which marks changes with borders too.
  if (theme === "contrast") return base;
  const added = toMonacoHex(readToken("--success-soft"));
  const removed = toMonacoHex(readToken("--danger-soft"));
  const background = toMonacoHex(readToken("--bg-panel"));
  const comment = toMonacoHex(readToken("--text-muted"));
  if (!added || !removed || !background || !comment) return base;
  const name = `studio-${theme}`;
  monaco.editor.defineTheme(name, {
    base: theme === "light" ? "vs" : "vs-dark",
    inherit: true,
    rules: [{ token: "comment", foreground: comment.slice(1, 7) }],
    colors: {
      "editor.background": background,
      "editorGutter.background": background,
      "diffEditor.insertedLineBackground": added,
      "diffEditor.removedLineBackground": removed,
      // The words that changed, a second time over the line's own tint.
      "diffEditor.insertedTextBackground": added,
      "diffEditor.removedTextBackground": removed,
    },
  });
  return name;
}

/** Monaco's theme for the palette in use; keeps every editor in step with later changes. */
export function followMonacoTheme(): string {
  if (!following) {
    following = true;
    onThemeChange((theme) => monaco.editor.setTheme(studioTheme(theme)));
  }
  return studioTheme(currentTheme());
}
