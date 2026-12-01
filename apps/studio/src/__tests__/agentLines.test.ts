import { describe, expect, it } from "vitest";
import { markLines } from "../state/attribution";
import { agentLineClass, agentLineHover, escapeMarkdown, SHOW_RECEIPT_COMMAND } from "../utils/agentLines";

const turns = [
  { turn: 1, prompt: "Add a *greeting* to app.py", verification: { command: "pytest -q", passed: true, reason: "" } },
  { turn: 2, prompt: "", verification: { command: "npm test", passed: false, reason: "2 failed" } },
];

describe("agent line marks", () => {
  it("joins each range with its turn", () => {
    const marks = markLines(
      [
        { start: 2, end: 3, turn: 1, toolCallId: "c1" },
        { start: 9, end: 9, turn: 2, toolCallId: "c2" },
        { start: 12, end: 12, turn: 7, toolCallId: "c3" },
      ],
      turns,
    );
    expect(marks.map((m) => [m.start, m.prompt, m.verification?.passed])).toEqual([
      [2, "Add a *greeting* to app.py", true],
      [9, "", false],
      [12, "", undefined],
    ]);
  });

  it("shows the turn, prompt, verification and a receipt link on hover", () => {
    const [ok, failed, none] = markLines(
      [
        { start: 2, end: 3, turn: 1, toolCallId: "c1" },
        { start: 9, end: 9, turn: 2, toolCallId: "c2" },
        { start: 12, end: 12, turn: 7, toolCallId: "c3" },
      ],
      turns,
    );
    const hover = agentLineHover(ok);
    expect(hover).toContain("**Agent, turn 1** · wrote lines 2–3");
    expect(hover).toContain("> Add a \\*greeting\\* to app\\.py");
    expect(hover).toContain("✓ Verified: `pytest -q` passed");
    expect(hover).toContain(`(command:${SHOW_RECEIPT_COMMAND}?${encodeURIComponent("[1]")})`);
    expect(agentLineHover(failed)).toContain("✗ Verification failed: `npm test` · 2 failed");
    expect(agentLineHover(none)).toContain("No verification ran in this turn");
    expect(agentLineClass(failed)).toBe("agent-line-glyph is-failed");
    expect(agentLineClass(ok)).toBe("agent-line-glyph");
  });

  it("escapes Markdown in prompts", () => {
    expect(escapeMarkdown("[link](javascript:x)")).toBe("\\[link\\]\\(javascript:x\\)");
  });
});
