import { describe, expect, it } from "vitest";
import { monacoTheme, nextTheme, resolveTheme } from "../theme/theme";

describe("theme", () => {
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
