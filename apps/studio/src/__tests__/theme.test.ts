import { describe, expect, it, vi } from "vitest";
import { toMonacoHex } from "../theme/monacoTheme";
import { monacoTheme, nextTheme, resolveTheme } from "../theme/theme";

vi.mock("monaco-editor", () => ({ editor: {} }));

describe("theme", () => {
  it("gives Monaco the palette's colours as hex, and nothing it cannot read", () => {
    expect(toMonacoHex("#fff")).toBe("#ffffff");
    expect(toMonacoHex("rgba(34, 197, 94, 0.14)")).toBe("#22c55e24");
    expect(toMonacoHex("rgb(0, 0, 0)")).toBe("#000000ff");
    expect(toMonacoHex("var(--x)")).toBeUndefined();
  });

  it("follows the OS only while the preference is system", () => {
    expect(resolveTheme("system", true, false)).toBe("light");
    expect(resolveTheme("system", false, false)).toBe("dark");
    expect(resolveTheme("system", true, true)).toBe("contrast");
    expect(resolveTheme("dark", true, true)).toBe("dark");
  });

  it("cycles through every preference", () => {
    expect(nextTheme("system")).toBe("dark");
    expect(nextTheme("contrast")).toBe("system");
  });

  it("maps each palette to a Monaco theme", () => {
    expect([monacoTheme("dark"), monacoTheme("light"), monacoTheme("contrast")]).toEqual(["vs-dark", "vs", "hc-black"]);
  });
});
