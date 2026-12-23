/**
 * Show invisible and control characters, so text cannot hide or move other text.
 * The terminal does the same (`printable` in `cli/connections.py`).
 */
export function visibleText(text: string): string {
  return text.replace(/[\p{Cc}\p{Cf}]/gu, (char) =>
    char === "\n" || char === "\t" ? char : `\\u${(char.codePointAt(0) ?? 0).toString(16).padStart(4, "0")}`,
  );
}
