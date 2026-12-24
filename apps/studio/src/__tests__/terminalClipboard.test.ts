import { describe, expect, it } from "vitest";
import { clipboardKey } from "../utils/terminalClipboard";

const [C, V, INSERT] = [67, 86, 45];
const key = (keyCode: number, held: Partial<KeyboardEvent> = {}) => ({
  type: "keydown",
  keyCode,
  ctrlKey: true,
  shiftKey: false,
  altKey: false,
  metaKey: false,
  ...held,
});

describe("clipboardKey", () => {
  it("follows Windows terminals", () => {
    expect(clipboardKey(key(V), "Win32", false)).toBe("paste");
    expect(clipboardKey(key(C), "Win32", true)).toBe("copy");
    expect(clipboardKey(key(C), "Win32", false)).toBeNull();
  });

  it("leaves plain Ctrl+C and Ctrl+V to the shell on Linux", () => {
    expect(clipboardKey(key(V), "Linux x86_64", false)).toBeNull();
    expect(clipboardKey(key(C), "Linux x86_64", true)).toBeNull();
  });

  it.each(["Win32", "Linux x86_64"])("takes Ctrl+Shift+C, Ctrl+Shift+V and Ctrl+Insert on %s", (platform) => {
    expect(clipboardKey(key(V, { shiftKey: true }), platform, false)).toBe("paste");
    expect(clipboardKey(key(C, { shiftKey: true }), platform, true)).toBe("copy");
    expect(clipboardKey(key(INSERT), platform, true)).toBe("copy");
  });

  it("leaves Ctrl on macOS, AltGr and key releases alone", () => {
    expect(clipboardKey(key(V, { shiftKey: true }), "MacIntel", false)).toBeNull();
    expect(clipboardKey(key(V, { altKey: true }), "Win32", false)).toBeNull();
    expect(clipboardKey(key(V, { type: "keyup" }), "Win32", false)).toBeNull();
  });
});
