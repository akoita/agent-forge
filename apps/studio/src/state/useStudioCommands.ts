import { useCallback, useEffect, useMemo, useRef } from "react";
import { useStudioActions } from "../hooks/useStudioActions";
import { DEFAULT_LAYOUT } from "../types/workspace";
import { actionForEvent, collectHistory, type HistoryItem, type StudioAction } from "../utils/actions";
import { conversationMarkdown } from "../utils/conversation";
import { openLink } from "../utils/links";
import { desktopQuit } from "./desktopUpdates";
import type { StudioStore } from "./useStudioStore";
import { sidePanelOpen, type ViewState } from "./views";

/** Editor width in focus mode, and the most the agent-first layout returns to. */
export const EDITOR_WIDTH_MAX = 70;
const AGENT_FOCUS_EDITOR_MAX = 50;

/**
 * The action registry for this store, the palette's history, and the one
 * global shortcut handler.
 */
export function useStudioCommands(store: StudioStore) {
  const { agent, conn, editor, layout, updateLayout, views, viewDispatch: dispatch, client } = store;
  const set = useCallback((patch: Partial<ViewState>) => dispatch({ type: "set", patch }), [dispatch]);

  const agentWidthRef = useRef(layout.editorWidth);
  const toggleFocus = useCallback(() => {
    if (layout.focus === "agent") {
      // Remember the agent-first width so switching back restores it.
      agentWidthRef.current = layout.editorWidth;
      set({ agent: true });
      updateLayout({ focus: "editor", editorWidth: EDITOR_WIDTH_MAX });
    } else {
      updateLayout({ focus: "agent", editorWidth: Math.min(agentWidthRef.current, AGENT_FOCUS_EDITOR_MAX) });
    }
  }, [layout.editorWidth, layout.focus, set, updateLayout]);

  const { memory, superAgent } = store;
  const baseActions = useStudioActions({
    connected: conn.connected,
    hasFolder: Boolean(conn.workspaceRoot),
    canOpenFolder: conn.canOpenFolder,
    hasActiveTab: Boolean(editor.activePath),
    activeIsMarkdown: editor.activeIsMarkdown,
    hasSession: Boolean(agent.activeSessionId),
    promptRunning: agent.promptRunning,
    hasDiffs: store.allDiffs.length > 0 || store.changes.enabled,
    canManageKeys: store.keys.canManage,
    canListProcesses: Boolean(client.listSandboxActivity),
    openPalette: () => set({ palette: true }),
    openShortcuts: () => set({ shortcuts: true }),
    openAbout: () => set({ about: true }),
    openLink,
    quit: desktopQuit(),
    openQuickOpen: () => set({ quickOpen: true }),
    openFolder: () => set({ folderPicker: true }),
    canStartScratch: Boolean(store.startScratch),
    startScratch: () =>
      void store.startScratch?.().catch((err) => store.notices.reportError(err, "Failed to start a conversation.")),
    saveActive: () => void store.saveActive(),
    closeActiveTab: () => {
      if (editor.activePath) editor.dispatch({ type: "close", path: editor.activePath });
    },
    toggleMarkdownView: () => editor.setMarkdownView((prev) => (prev === "preview" ? "edit" : "preview")),
    refresh: () => void store.refresh(),
    disconnect: () => void store.disconnect(),
    focusPrompt: store.focusPrompt,
    toggleAgent: () => dispatch({ type: "toggle", view: "agent" }),
    toggleSessions: () =>
      dispatch({ type: "set", patch: views.sessions ? { sessions: false } : { sessions: true, agent: true } }),
    toggleExplorer: () => {
      // The file tree shares its slot with the other side panels: from one of them, go to the files.
      if (sidePanelOpen(views)) {
        set({ sessions: false, memory: false, extensions: false });
        updateLayout({ explorerCollapsed: false });
      } else {
        updateLayout({ explorerCollapsed: !layout.explorerCollapsed });
      }
    },
    toggleFocus,
    focus: layout.focus ?? DEFAULT_LAYOUT.focus,
    theme: layout.theme ?? DEFAULT_LAYOUT.theme,
    setTheme: (theme) => updateLayout({ theme }),
    activityExpanded: layout.activityExpanded ?? DEFAULT_LAYOUT.activityExpanded,
    activityHidden: layout.activityHidden ?? false,
    toggleActivityBar: () => updateLayout({ activityHidden: !layout.activityHidden }),
    toggleActivityLabels: () => updateLayout({ activityExpanded: !layout.activityExpanded }),
    toggleMemory: () => {
      if (!views.memory) void memory.load();
      dispatch({ type: "toggle", view: "memory" });
    },
    toggleExtensions: () => dispatch({ type: "toggle", view: "extensions" }),
    turnRole: agent.turnRole,
    switchAgent: store.switchAgent,
    hasSwarms: superAgent.swarms.length > 0,
    showSwarms: () => {
      set({ agent: true });
      const newest = superAgent.swarms[0];
      if (newest) superAgent.selectSwarm(newest.id);
    },
    hasThreadSettings:
      Boolean(client.updateThreadSettings) && (agent.turnRole === "supervisor" || superAgent.threads.length > 0),
    showThreadSettings: () => {
      set({ agent: true });
      superAgent.setSettingsAsked(true);
    },
    toggleTerminal: () => dispatch({ type: "toggle", view: "terminal" }),
    toggleVerification: () => dispatch({ type: "toggleTray", tray: "verification" }),
    toggleProcesses: () => dispatch({ type: "toggleTray", tray: "processes" }),
    canClearAgentLines: store.attribution.canClear,
    clearAgentLines: () => void store.attribution.clear(),
    reviewDiffs: () => {
      // The Changes button is a toggle: a second click goes back to the files.
      if (views.changes || views.reviewingDiff) dispatch({ type: "showFiles" });
      else if (store.changes.enabled) store.openChanges();
      else set({ previewOpen: false, reviewingDiff: true });
    },
    openApiKeys: () => store.openApiKeys(),
    newConversation: () => void agent.createNewSession(),
    stopTurn: agent.cancelTurn,
    hasMessages: agent.timeline.some((entry) => entry.kind === "user" || entry.kind === "assistant"),
    copyConversation: () =>
      void navigator.clipboard
        .writeText(conversationMarkdown(agent.timeline))
        .then(() => store.notices.setStatus("Conversation copied"))
        .catch(() => store.notices.setStatus("The browser did not allow copying")),
    dryRun: store.runDryRun,
    planMode: store.planMode,
    togglePlanMode: store.togglePlanMode,
    hasOpenPlan: Boolean(agent.plan?.steps.some((step) => step.status !== "completed")),
    runPlan: () => void store.runPlan(),
    recheckModel: agent.recheckModel,
  });

  // One palette entry per other open project, to switch without the mouse.
  const { host, project } = store;
  const actions = useMemo(() => {
    if (!host || !project) return baseActions;
    const switches: StudioAction[] = host.projects
      .filter((p) => p.root !== project)
      .map((p) => ({
        id: `project.switch:${p.root}`,
        category: "Project",
        title: `Switch to project ${p.name}`,
        enabled: true,
        run: () => host.select(p.root),
      }));
    return [...baseActions, ...switches];
  }, [baseActions, host, project]);

  const history = useMemo(
    () => collectHistory(agent.timeline, agent.sessions, agent.activeSessionId),
    [agent.timeline, agent.sessions, agent.activeSessionId],
  );
  const pickHistory = useCallback(
    (item: HistoryItem) => {
      if (item.kind === "file") {
        store.showFile(item.value);
      } else if (item.kind === "session") {
        set({ agent: true });
        void agent.selectSession(item.value);
      } else {
        // A past prompt or command goes back in the prompt box to edit and send.
        store.setDraft(item.kind === "command" ? `Run \`${item.value}\`` : item.value);
      }
    },
    [agent, set, store],
  );

  // One handler for every shortcut in the registry.
  const actionsRef = useRef(actions);
  actionsRef.current = actions;
  const activeRef = useRef(store.active);
  activeRef.current = store.active;
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent): void {
      // Projects open in the background keep their state but not the keyboard.
      if (!activeRef.current) return;
      const action = actionForEvent(actionsRef.current, event);
      if (action) {
        event.preventDefault();
        action.run();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  return { actions, history, pickHistory };
}
