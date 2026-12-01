import { describe, expect, it } from "vitest";
import type { ChangedFile, TurnReceipt } from "../types/acp";
import { changesDiff, contextBlocks, contextCandidates, MAX_CONTEXT_CHARS, rankMentions } from "../utils/mentions";

const changed: ChangedFile = {
  path: "app.py",
  status: "modified",
  binary: false,
  turn: 1,
  hunks: [
    {
      id: "h1",
      oldStart: 2,
      oldLines: 1,
      newStart: 2,
      newLines: 1,
      lines: [
        { kind: " ", text: "a" },
        { kind: "-", text: "b" },
        { kind: "+", text: "B" },
      ],
    },
  ],
};

const receipt: TurnReceipt = {
  runId: "r1",
  files: [{ path: "app.py", added: 1, removed: 1, edits: 1 }],
  commands: [],
  verification: { command: "pytest", passed: true, exitCode: 0, reason: "" },
  tokens: { prompt: 1, completion: 1, total: 2 },
  costUsd: 0,
  durationSeconds: 1,
} as unknown as TurnReceipt;

describe("@ mentions", () => {
  it("sends files, folders and symbols as links and the rest as text", () => {
    const blocks = contextBlocks(
      [
        { kind: "file", label: "src/my app.py", path: "src/my app.py" },
        { kind: "folder", label: "src/", path: "src" },
        { kind: "symbol", label: "Pet.adopt", path: "pet.py", line: 7, detail: "def adopt(self)" },
        { kind: "selection", label: "Selection", path: "pet.py", line: 2, endLine: 4, text: "x" },
        { kind: "receipt", label: "Receipt of turn 3", detail: "3", text: "r" },
        { kind: "terminal", label: "Terminal output", text: "t".repeat(MAX_CONTEXT_CHARS + 5) },
      ],
      "/home/me/repo/",
    );
    expect(blocks[0]).toEqual({
      type: "resource_link",
      uri: "file:///home/me/repo/src/my%20app.py",
      name: "src/my app.py",
    });
    expect(blocks[1]).toEqual({ type: "resource_link", uri: "file:///home/me/repo/src/", name: "src/" });
    expect(blocks[2]).toMatchObject({
      uri: "file:///home/me/repo/pet.py#L7",
      name: "Pet.adopt",
      description: "def adopt(self)",
    });
    expect(blocks[3]).toEqual({
      type: "resource",
      resource: { uri: "file:///home/me/repo/pet.py#L2-L4", mimeType: "text/plain", text: "x" },
    });
    expect(blocks[4]).toMatchObject({ resource: { uri: "agentforge:receipt/3", text: "r" } });
    const terminal = (blocks[5].resource as { text: string }).text;
    expect(terminal).toContain(`cut at ${MAX_CONTEXT_CHARS} characters`);
  });

  it("offers the selection, terminal, problems, changes and receipts that exist now", () => {
    const items = contextCandidates({
      selection: { path: "app.py", line: 2, endLine: 3, text: "b\nc" },
      terminalText: "$ ls\n",
      diagnostics: [{ path: "app.py", line: 2, column: 4, severity: "error", message: "bad", source: "ruff" }],
      changes: [changed],
      receipts: [
        { turn: 1, receipt },
        { turn: 2, receipt },
      ],
    });
    expect(items.map((i) => i.label)).toEqual([
      "Selection, app.py lines 2–3",
      "Terminal output",
      "Problems (1)",
      "Changes not reviewed (1 file)",
      "Receipt of turn 2",
      "Receipt of turn 1",
    ]);
    expect(items[2].text).toBe("app.py:2:4 error bad (ruff)");
    expect(
      contextCandidates({ selection: null, terminalText: " \n", diagnostics: [], changes: [], receipts: [] }),
    ).toEqual([]);
  });

  it("writes unreviewed hunks as a unified diff", () => {
    expect(changesDiff([changed])).toBe("--- a/app.py\n+++ b/app.py\n@@ -2,1 +2,1 @@\n a\n-b\n+B");
  });

  it("ranks across files, folders, symbols and context", () => {
    const entries = [
      { path: "src", name: "src", kind: "directory" as const, size: 0, mtime_ns: 1 },
      { path: "src/pet.py", name: "pet.py", kind: "file" as const, size: 1, mtime_ns: 1 },
    ];
    const symbols = [{ name: "adopt", kind: "method", path: "src/pet.py", line: 7, parent: "Pet", signature: "" }];
    expect(rankMentions("adopt", [], entries, symbols, 5).map((m) => m.label)).toEqual(["Pet.adopt"]);
    expect(rankMentions("pet", [], entries, symbols, 5)[0].label).toBe("src/pet.py");
    expect(rankMentions("term", [{ kind: "terminal", label: "Terminal output" }], entries, symbols, 5)[0].kind).toBe(
      "terminal",
    );
    expect(rankMentions("", [], entries, symbols, 5).map((m) => m.label)).toEqual(["src/pet.py"]);
  });
});
