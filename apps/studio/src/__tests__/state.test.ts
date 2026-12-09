import { describe, expect, it } from "vitest";
import { INITIAL_TABS, tabsReducer, type TabsState } from "../state/editorTabs";
import { INITIAL_VIEWS, viewsReducer } from "../state/views";
import type { OpenTab } from "../types/workspace";

const tab = (path: string, content = "a"): OpenTab => ({
  path,
  language: "plaintext",
  content,
  savedContent: content,
  dirty: false,
});

function withTabs(...paths: string[]): TabsState {
  return paths.reduce((state, path) => tabsReducer(state, { type: "open", tab: tab(path), line: null }), INITIAL_TABS);
}

describe("tabsReducer", () => {
  it("opens a file once and makes it active", () => {
    const state = tabsReducer(withTabs("a.ts", "b.ts"), { type: "open", tab: tab("a.ts"), line: 3 });
    expect(state.tabs.map((t) => t.path)).toEqual(["b.ts", "a.ts"]);
    expect(state.activePath).toBe("a.ts");
    expect(state.focusLine).toBe(3);
  });

  it("marks edits dirty and clears them on save", () => {
    let state = tabsReducer(withTabs("a.ts"), { type: "edit", path: "a.ts", content: "b" });
    expect(state.tabs[0].dirty).toBe(true);
    state = tabsReducer(state, { type: "saved", path: "a.ts", content: "b" });
    expect(state.tabs[0]).toMatchObject({ savedContent: "b", dirty: false });
  });

  it("activates the last tab when the active one closes", () => {
    const state = tabsReducer(withTabs("a.ts", "b.ts", "c.ts"), { type: "close", path: "c.ts" });
    expect(state.activePath).toBe("b.ts");
    expect(tabsReducer(state, { type: "close", path: "a.ts" }).activePath).toBe("b.ts");
  });

  it("takes disk changes into clean tabs and flags a conflict on dirty ones", () => {
    let state = tabsReducer(withTabs("clean.ts", "dirty.ts"), { type: "edit", path: "dirty.ts", content: "mine" });
    state = tabsReducer(state, {
      type: "disk",
      fresh: new Map([
        ["clean.ts", "disk"],
        ["dirty.ts", "theirs"],
      ]),
    });
    expect(state.tabs[0]).toMatchObject({ content: "disk", dirty: false });
    expect(state.tabs[1]).toMatchObject({ content: "mine", diskContent: "theirs" });

    const kept = tabsReducer(state, { type: "resolveConflict", path: "dirty.ts", useDisk: false });
    expect(kept.tabs[1]).toMatchObject({ content: "mine", savedContent: "theirs", dirty: true, diskContent: undefined });
    const loaded = tabsReducer(state, { type: "resolveConflict", path: "dirty.ts", useDisk: true });
    expect(loaded.tabs[1]).toMatchObject({ content: "theirs", dirty: false, diskContent: undefined });
  });
});

describe("viewsReducer", () => {
  it("keeps one bottom tray open at a time", () => {
    let state = viewsReducer(INITIAL_VIEWS, { type: "toggleTray", tray: "verification" });
    state = viewsReducer(state, { type: "toggleTray", tray: "processes" });
    expect(state).toMatchObject({ verification: false, processes: true });
    expect(viewsReducer(state, { type: "toggleTray", tray: "processes" }).processes).toBe(false);
  });

  it("shows the Agent or the Super-Agent in the chat slot, never both, and closing the Super-Agent goes back to the Agent", () => {
    const superOpen = viewsReducer({ ...INITIAL_VIEWS, agent: true }, { type: "toggle", view: "superAgent" });
    expect(superOpen).toMatchObject({ agent: false, superAgent: true });
    expect(viewsReducer(superOpen, { type: "set", patch: { agent: true } })).toMatchObject({ agent: true, superAgent: false });
    expect(viewsReducer(superOpen, { type: "toggle", view: "superAgent" })).toMatchObject({ agent: true, superAgent: false });
  });

  it("keeps one side panel beside the chat: sessions and repo memory replace each other", () => {
    const sessions = viewsReducer({ ...INITIAL_VIEWS, agent: true }, { type: "set", patch: { sessions: true } });
    const memory = viewsReducer(sessions, { type: "toggle", view: "memory" });
    expect(memory).toMatchObject({ memory: true, sessions: false, agent: true });
    expect(viewsReducer(memory, { type: "set", patch: { sessions: true, agent: true } })).toMatchObject({
      memory: false,
      sessions: true,
    });
    expect(viewsReducer(memory, { type: "toggle", view: "memory" })).toMatchObject({ memory: false, sessions: false });
  });

  it("shows files again after a diff review or preview", () => {
    const state = viewsReducer(INITIAL_VIEWS, { type: "set", patch: { reviewingDiff: true, previewOpen: true } });
    expect(viewsReducer(state, { type: "showFiles" })).toMatchObject({ reviewingDiff: false, previewOpen: false });
  });
});
