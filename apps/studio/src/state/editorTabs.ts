import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import type { MarkdownViewMode, OpenTab, WorkspaceTransport } from "../types/workspace";
import { detectLanguage } from "../utils/fuzzy";
import { normalizeWorkspacePath } from "../utils/paths";
import type { Notices } from "./notices";

export interface TabsState {
  tabs: OpenTab[];
  activePath: string | null;
  /** Line to reveal once, after opening or selecting a file. */
  focusLine: number | null;
}

export type TabsAction =
  | { type: "open"; tab: OpenTab; line: number | null }
  | { type: "select"; path: string; line: number | null }
  | { type: "edit"; path: string; content: string }
  /** The buffer was written: `content` is now on disk. */
  | { type: "saved"; path: string; content: string }
  /** Something else wrote the file; the tab takes the new content. */
  | { type: "written"; path: string; content: string }
  | { type: "revert"; path: string }
  | { type: "close"; path: string }
  /** Fresh disk contents for some tabs. */
  | { type: "disk"; fresh: Map<string, string> }
  | { type: "resolveConflict"; path: string; useDisk: boolean }
  | { type: "reset" };

export const INITIAL_TABS: TabsState = { tabs: [], activePath: null, focusLine: null };

function mapTab(state: TabsState, path: string, fn: (tab: OpenTab) => OpenTab): TabsState {
  return { ...state, tabs: state.tabs.map((tab) => (tab.path === path ? fn(tab) : tab)) };
}

export function tabsReducer(state: TabsState, action: TabsAction): TabsState {
  switch (action.type) {
    case "open":
      return {
        tabs: [...state.tabs.filter((t) => t.path !== action.tab.path), action.tab],
        activePath: action.tab.path,
        focusLine: action.line,
      };
    case "select":
      return { ...state, activePath: action.path, focusLine: action.line };
    case "edit":
      return mapTab(state, action.path, (tab) => ({
        ...tab,
        content: action.content,
        dirty: action.content !== tab.savedContent,
      }));
    case "saved":
      return mapTab(state, action.path, (tab) => ({
        ...tab,
        savedContent: action.content,
        dirty: false,
        diskContent: undefined,
      }));
    case "written":
      return mapTab(state, action.path, (tab) => ({
        ...tab,
        content: action.content,
        savedContent: action.content,
        dirty: false,
      }));
    case "revert":
      return mapTab(state, action.path, (tab) => ({ ...tab, content: tab.savedContent, dirty: false }));
    case "close": {
      const tabs = state.tabs.filter((tab) => tab.path !== action.path);
      const activePath =
        state.activePath === action.path ? (tabs.length > 0 ? tabs[tabs.length - 1].path : null) : state.activePath;
      return { ...state, tabs, activePath };
    }
    case "disk":
      // Clean tabs take the disk version; dirty tabs keep the user's edits and
      // record the disk version so the editor can offer to resolve the conflict.
      return {
        ...state,
        tabs: state.tabs.map((tab) => {
          const disk = action.fresh.get(tab.path);
          if (disk === undefined || disk === tab.savedContent) return tab;
          if (!tab.dirty) return { ...tab, content: disk, savedContent: disk, diskContent: undefined };
          return disk === tab.content
            ? { ...tab, savedContent: disk, dirty: false, diskContent: undefined }
            : { ...tab, diskContent: disk };
        }),
      };
    case "resolveConflict":
      return mapTab(state, action.path, (tab) => {
        if (tab.diskContent === undefined) return tab;
        const disk = tab.diskContent;
        return action.useDisk
          ? { ...tab, content: disk, savedContent: disk, dirty: false, diskContent: undefined }
          : { ...tab, savedContent: disk, dirty: tab.content !== disk, diskContent: undefined };
      });
    case "reset":
      return INITIAL_TABS;
  }
}

/** Open files, the active one, and how a Markdown file is shown. */
export function useEditorTabs(client: WorkspaceTransport, notices: Notices) {
  const [state, dispatch] = useReducer(tabsReducer, INITIAL_TABS);
  // One view for every Markdown tab; opening a README shows it rendered first.
  const [markdownView, setMarkdownView] = useState<MarkdownViewMode>("preview");
  const [scrollRatio, setScrollRatio] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const { setStatus, clearError, reportError } = notices;

  const tabsRef = useRef<OpenTab[]>([]);
  useEffect(() => {
    tabsRef.current = state.tabs;
  }, [state.tabs]);

  /** Re-read open tabs so the editor shows files changed on disk. */
  const syncFromDisk = useCallback(
    async (onlyPaths?: ReadonlySet<string>) => {
      const targets = tabsRef.current.filter((tab) => !tab.loading && (!onlyPaths || onlyPaths.has(tab.path)));
      if (targets.length === 0) return;
      const results = await Promise.allSettled(targets.map((tab) => client.readFile(tab.path)));
      const fresh = new Map<string, string>();
      results.forEach((result, idx) => {
        if (result.status === "fulfilled") fresh.set(targets[idx].path, result.value.content);
      });
      if (fresh.size > 0) dispatch({ type: "disk", fresh });
    },
    [client],
  );

  /** Unsaved edits the agent should read instead of the file on disk. */
  const readFileBuffer = useCallback(
    (rawPath: string): string | null => {
      const relPath = normalizeWorkspacePath(rawPath, client.getWorkspaceRoot?.() ?? "");
      const match = tabsRef.current.find((tab) => tab.path === relPath && tab.dirty);
      return match ? match.content : null;
    },
    [client],
  );

  const openFile = useCallback(
    async (filePath: string, line: number | null = null) => {
      clearError();
      if (tabsRef.current.some((tab) => tab.path === filePath)) {
        dispatch({ type: "select", path: filePath, line });
        return;
      }
      try {
        const file = await client.readFile(filePath);
        const tab: OpenTab = {
          path: file.path,
          language: detectLanguage(file.path),
          content: file.content,
          savedContent: file.content,
          dirty: false,
        };
        dispatch({ type: "open", tab, line });
        setStatus(`Opened ${file.path}`);
      } catch (err) {
        reportError(err, `Failed to open ${filePath}`);
      }
    },
    [client, clearError, reportError, setStatus],
  );

  const activeTab = useMemo(
    () => state.tabs.find((tab) => tab.path === state.activePath) ?? null,
    [state.activePath, state.tabs],
  );

  /** Write the active tab; returns true when it saved. */
  const saveActive = useCallback(async (): Promise<boolean> => {
    if (!activeTab || !activeTab.dirty) return false;
    setSaving(true);
    clearError();
    try {
      await client.writeFile(activeTab.path, activeTab.content);
      dispatch({ type: "saved", path: activeTab.path, content: activeTab.content });
      setStatus(`Saved ${activeTab.path}`);
      return true;
    } catch (err) {
      reportError(err, `Failed to save ${activeTab.path}`);
      return false;
    } finally {
      setSaving(false);
    }
  }, [activeTab, client, clearError, reportError, setStatus]);

  const revertActive = useCallback(() => {
    if (!state.activePath) return;
    dispatch({ type: "revert", path: state.activePath });
    setStatus(`Reverted ${state.activePath}`);
  }, [setStatus, state.activePath]);

  const activeIsMarkdown = activeTab?.language === "markdown";
  const dirtyPaths = useMemo(() => new Set(state.tabs.filter((t) => t.dirty).map((t) => t.path)), [state.tabs]);

  return {
    ...state,
    dispatch,
    activeTab,
    activeIsMarkdown,
    viewMode: (activeIsMarkdown ? markdownView : "edit") as MarkdownViewMode,
    markdownView,
    setMarkdownView,
    scrollRatio,
    setScrollRatio,
    saving,
    dirtyPaths,
    syncFromDisk,
    readFileBuffer,
    openFile,
    saveActive,
    revertActive,
  };
}

export type EditorTabs = ReturnType<typeof useEditorTabs>;
