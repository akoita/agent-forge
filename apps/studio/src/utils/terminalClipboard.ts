/** What a key press does to the clipboard in the terminal; `null` leaves the key to the shell. */
export type ClipboardKey = "copy" | "paste" | null;

type Key = Pick<KeyboardEvent, "type" | "keyCode" | "ctrlKey" | "shiftKey" | "altKey" | "metaKey">;

const [C, V, INSERT] = [67, 86, 45];

/**
 * Follow each system's terminals. Ctrl+Shift+C and Ctrl+Shift+V work on Windows
 * and Linux. Plain Ctrl+V pastes and Ctrl+C copies a selection on Windows only:
 * elsewhere the shell gets them. macOS uses Cmd, which never reaches the shell.
 */
export function clipboardKey(event: Key, platform: string, hasSelection: boolean): ClipboardKey {
  if (event.type !== "keydown" || !event.ctrlKey || event.altKey || event.metaKey || /mac/i.test(platform)) return null;
  const windows = /^win/i.test(platform);
  // Key codes follow the keyboard layout and stay the same in non-Latin ones.
  if (event.keyCode === V && (event.shiftKey || windows)) return "paste";
  if (event.keyCode === C && (event.shiftKey || (windows && hasSelection))) return "copy";
  if (event.keyCode === INSERT && !event.shiftKey && hasSelection) return "copy";
  return null;
}
