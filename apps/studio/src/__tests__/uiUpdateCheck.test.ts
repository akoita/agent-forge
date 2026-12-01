import { describe, expect, it } from "vitest";
import { loadedEntryScript, servedEntryScript } from "../hooks/useUiUpdateCheck";

describe("UI update check", () => {
  it("reads the hashed entry script from the page and from the served index", () => {
    const doc = document.implementation.createHTMLDocument("x");
    const script = doc.createElement("script");
    script.setAttribute("src", "/assets/index-BbO5V2iJ.js");
    doc.head.appendChild(script);
    expect(loadedEntryScript(doc)).toBe("/assets/index-BbO5V2iJ.js");
    expect(servedEntryScript('<script type="module" src="/assets/index-Zz9.js"></script>')).toBe(
      "/assets/index-Zz9.js",
    );
    expect(loadedEntryScript(document.implementation.createHTMLDocument("dev"))).toBe("");
  });
});
