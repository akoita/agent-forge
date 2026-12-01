import { describe, expect, it } from "vitest";
import type { ChangeHunk } from "../types/acp";
import { actionPrompt, inlineDiff, inlineEditPrompt, type EditorTarget } from "../utils/inlineEdit";

const target: EditorTarget = { path: "app.py", line: 3, endLine: 5, text: "x = 1\n", empty: false };

describe("inline edit", () => {
  it("places added lines and removed blocks in the file as it is now", () => {
    const hunks: ChangeHunk[] = [
      {
        id: "h1",
        oldStart: 2,
        oldLines: 1,
        newStart: 2,
        newLines: 2,
        lines: [
          { kind: " ", text: "a" },
          { kind: "-", text: "b" },
          { kind: "+", text: "B" },
          { kind: "+", text: "B2" },
          { kind: " ", text: "c" },
        ],
      },
      {
        id: "h2",
        oldStart: 9,
        oldLines: 2,
        newStart: 10,
        newLines: 0,
        lines: [
          { kind: " ", text: "i" },
          { kind: "-", text: "j" },
          { kind: "-", text: "k" },
        ],
      },
    ];
    expect(inlineDiff(hunks)).toEqual({
      added: [2, 3],
      removed: [
        { afterLine: 1, lines: ["b"] },
        { afterLine: 9, lines: ["j", "k"] },
      ],
    });
  });

  it("asks for a change to the selected lines only", () => {
    const text = inlineEditPrompt(target, "  use a constant ");
    expect(text).toContain("Edit app.py, lines 3–5: use a constant");
    expect(text).toContain("Change only what this needs");
  });

  it("builds the selection actions' prompts", () => {
    expect(actionPrompt("explain", target, []).text).toContain("Do not change files");
    expect(actionPrompt("test", target, []).text).toContain("Write tests");
    expect(actionPrompt("fix", target, []).text).toContain("Find and fix the bug");
    const fix = actionPrompt("fix", target, [
      { path: "app.py", line: 4, severity: "error", message: "undefined name" },
      { path: "app.py", line: 9, severity: "error", message: "elsewhere" },
      { path: "other.py", line: 4, severity: "error", message: "other file" },
    ]);
    expect(fix.text).toContain("Fix the attached problems");
    expect(fix.context.map((c) => c.kind)).toEqual(["selection", "problems"]);
    expect(fix.context[1].text).toBe("app.py:4:1 error undefined name");
  });
});
