import { describe, expect, it, vi } from "vitest";
import type { TimelineEntry } from "../hooks/useAcpSession";
import {
  actionForEvent,
  collectHistory,
  formatChord,
  searchPalette,
  type StudioAction,
} from "../utils/actions";

const key = (k: string, mods: Partial<KeyboardEvent> = {}) =>
  ({ key: k, ctrlKey: false, metaKey: false, shiftKey: false, altKey: false, ...mods }) as KeyboardEvent;

function action(id: string, title: string, extra: Partial<StudioAction> = {}): StudioAction {
  return { id, title, category: "View", enabled: true, run: vi.fn(), ...extra };
}

describe("action registry", () => {
  const palette = action("palette.open", "Show all actions", { keys: { mod: true, shift: true, key: "p" } });
  const quick = action("file.quickOpen", "Go to file", { category: "File", keys: { mod: true, key: "p" } });
  const off = action("file.save", "Save file", { category: "File", keys: { mod: true, key: "s" }, enabled: false });

  it("binds each shortcut to exactly its chord", () => {
    const actions = [palette, quick, off];
    expect(actionForEvent(actions, key("P", { ctrlKey: true, shiftKey: true }))).toBe(palette);
    expect(actionForEvent(actions, key("p", { metaKey: true }))).toBe(quick);
    expect(actionForEvent(actions, key("p"))).toBeUndefined();
    expect(actionForEvent(actions, key("s", { ctrlKey: true }))).toBeUndefined();
  });

  it("formats chords for each platform", () => {
    expect(formatChord({ mod: true, shift: true, key: "p" }, false)).toBe("Ctrl+Shift+P");
    expect(formatChord({ mod: true, shift: true, key: "p" }, true)).toBe("⌘⇧P");
  });

  it("lists enabled actions and ranks matches", () => {
    const all = searchPalette("", [palette, quick, off], []);
    expect(all.map((r) => (r.type === "action" ? r.action.id : ""))).toEqual(["palette.open", "file.quickOpen"]);
    const hit = searchPalette("go file", [palette, quick, off], []);
    expect(hit[0].type === "action" && hit[0].action.id).toBe("file.quickOpen");
  });
});

describe("session history", () => {
  const timeline: TimelineEntry[] = [
    { kind: "user", id: "u1", text: "Run the tests" },
    {
      kind: "tool",
      id: "t1",
      toolCallId: "c1",
      title: "run_shell",
      toolKind: "execute",
      status: "completed",
      rawInput: { command: "pytest -q" },
      content: [{ type: "diff", path: "src/app.py", newText: "x" }],
      locations: [{ path: "src/app.py" }],
    },
    { kind: "user", id: "u2", text: "Run the tests" },
  ];

  it("collects prompts, commands, files and other conversations without repeats", () => {
    const items = collectHistory(
      timeline,
      [
        { sessionId: "s1", cwd: "/w", title: "Current" },
        { sessionId: "s2", cwd: "/w", title: "Fix login bug" },
      ],
      "s1",
    );
    expect(items.map((i) => `${i.kind}:${i.value}`)).toEqual([
      "prompt:Run the tests",
      "command:pytest -q",
      "file:src/app.py",
      "session:s2",
    ]);
  });

  it("needs every query word in a history item", () => {
    const items = collectHistory(timeline, [], null);
    const hits = searchPalette("app src", [], items);
    expect(hits).toHaveLength(1);
    expect(hits[0].type === "history" && hits[0].item.kind).toBe("file");
    expect(searchPalette("", [], items)).toHaveLength(0);
  });
});
