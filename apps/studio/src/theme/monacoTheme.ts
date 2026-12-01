import * as monaco from "monaco-editor";
import { currentTheme, monacoTheme, onThemeChange } from "./theme";

let following = false;

/** Monaco's theme for the palette in use; keeps every editor in step with later changes. */
export function followMonacoTheme(): string {
  if (!following) {
    following = true;
    onThemeChange((theme) => monaco.editor.setTheme(monacoTheme(theme)));
  }
  return monacoTheme(currentTheme());
}
