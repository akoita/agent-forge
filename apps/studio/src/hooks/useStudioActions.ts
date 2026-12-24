import { useMemo } from "react";
import { nextTheme, THEME_LABELS, THEME_PREFERENCES, type ThemePreference } from "../theme/theme";
import type { SessionRole } from "../types/acp";
import type { StudioAction } from "../utils/actions";
import { LINKS } from "../utils/links";

/** What the registry needs from the app: state flags and the handlers actions call. */
export interface StudioActionDeps {
  connected: boolean;
  hasFolder: boolean;
  canOpenFolder: boolean;
  hasActiveTab: boolean;
  activeIsMarkdown: boolean;
  hasSession: boolean;
  promptRunning: boolean;
  hasDiffs: boolean;
  canManageKeys: boolean;
  canListProcesses: boolean;
  openPalette: () => void;
  openShortcuts: () => void;
  openAbout: () => void;
  openLink: (url: string) => void;
  /** Quit the desktop app; absent in a browser. */
  quit?: () => void;
  openQuickOpen: () => void;
  openFolder: () => void;
  canStartScratch: boolean;
  startScratch: () => void;
  saveActive: () => void;
  closeActiveTab: () => void;
  toggleMarkdownView: () => void;
  refresh: () => void;
  disconnect: () => void;
  focusPrompt: () => void;
  toggleAgent: () => void;
  toggleSessions: () => void;
  toggleExplorer: () => void;
  toggleFocus: () => void;
  /** Current focus mode, for the action's title. */
  focus: "agent" | "editor";
  /** Current theme preference, for the action's title. */
  theme: ThemePreference;
  setTheme: (theme: ThemePreference) => void;
  /** Whether the activity bar shows labels, for the action's title. */
  activityExpanded: boolean;
  activityHidden: boolean;
  toggleActivityBar: () => void;
  toggleActivityLabels: () => void;
  toggleMemory: () => void;
  toggleExtensions: () => void;
  /** Who takes the next message, for the action's title. */
  turnRole: SessionRole;
  switchAgent: () => void;
  /** Swarms are on and the folder has at least one. */
  hasSwarms: boolean;
  /** Open the chat on the newest swarm. */
  showSwarms: () => void;
  /** The Threads menu has settings to show. */
  hasThreadSettings: boolean;
  showThreadSettings: () => void;
  toggleTerminal: () => void;
  toggleVerification: () => void;
  toggleProcesses: () => void;
  reviewDiffs: () => void;
  /** The bridge keeps line marks for this conversation. */
  canClearAgentLines: boolean;
  clearAgentLines: () => void;
  openApiKeys: () => void;
  newConversation: () => void;
  stopTurn: () => void;
  hasMessages: boolean;
  copyConversation: () => void;
  dryRun: () => void;
  /** The session is in Plan mode, for the action's title. */
  planMode: boolean;
  togglePlanMode: () => void;
  /** The plan has steps left to do. */
  hasOpenPlan: boolean;
  runPlan: () => void;
  recheckModel: () => void;
}

/**
 * The single list of Studio actions. The command palette, the global shortcut
 * handler and the shortcuts view all read it.
 */
export function useStudioActions(deps: StudioActionDeps): StudioAction[] {
  const d = deps;
  // Every view works on the open folder. A bridge that cannot open one always has its own.
  const inFolder = d.connected && (d.hasFolder || !d.canOpenFolder);
  return useMemo<StudioAction[]>(
    () => [
      { id: "palette.open", category: "View", title: "Show all actions", keys: { mod: true, shift: true, key: "p" }, enabled: true, run: d.openPalette },
      { id: "help.shortcuts", category: "Help", title: "Keyboard shortcuts", enabled: true, run: d.openShortcuts },
      { id: "help.guide", category: "Help", title: "User guide", enabled: true, run: () => d.openLink(LINKS.guide) },
      { id: "help.news", category: "Help", title: "What's new", enabled: true, run: () => d.openLink(LINKS.releases) },
      { id: "help.report", category: "Help", title: "Report a problem", enabled: true, run: () => d.openLink(LINKS.report) },
      { id: "help.about", category: "Help", title: "About Agent Forge Studio", enabled: true, run: d.openAbout },
      { id: "file.quickOpen", category: "File", title: "Go to file…", keys: { mod: true, key: "p" }, enabled: d.connected && d.hasFolder, run: d.openQuickOpen },
      { id: "file.openFolder", category: "File", title: "Open folder…", enabled: d.connected && d.canOpenFolder, run: d.openFolder },
      { id: "file.save", category: "File", title: "Save file", keys: { mod: true, key: "s" }, enabled: d.connected && d.hasActiveTab, run: d.saveActive },
      { id: "file.close", category: "File", title: "Close file", enabled: d.hasActiveTab, run: d.closeActiveTab },
      { id: "file.markdownView", category: "File", title: "Toggle Markdown preview", keys: { mod: true, shift: true, key: "v" }, enabled: d.activeIsMarkdown, run: d.toggleMarkdownView },
      { id: "file.refresh", category: "File", title: "Refresh files", enabled: d.connected && d.hasFolder, run: d.refresh },
      { id: "agent.focus", category: "Agent", title: "Focus prompt box", keys: { mod: true, key: "l" }, enabled: inFolder, run: d.focusPrompt },
      { id: "agent.new", category: "Agent", title: "New conversation", enabled: d.connected && d.hasFolder && !d.promptRunning, run: d.newConversation },
      { id: "agent.newScratch", category: "Agent", title: "New conversation without a project", enabled: d.connected && d.canStartScratch, run: d.startScratch },
      {
        id: "agent.switch",
        category: "Agent",
        title: d.turnRole === "supervisor" ? "Switch to the Agent" : "Switch to the Super-Agent",
        keys: { mod: true, shift: true, key: "a" },
        enabled: d.hasSession,
        run: d.switchAgent,
      },
      { id: "agent.stop", category: "Agent", title: "Stop the running turn", enabled: d.promptRunning, run: d.stopTurn },
      { id: "agent.copy", category: "Agent", title: "Copy chat as Markdown", enabled: d.hasMessages, run: d.copyConversation },
      {
        id: "agent.planMode",
        category: "Agent",
        title: d.planMode ? "Leave Plan mode" : "Plan first (Plan mode)",
        enabled: d.hasSession && !d.promptRunning,
        run: d.togglePlanMode,
      },
      { id: "agent.runPlan", category: "Agent", title: "Carry out the plan", enabled: d.hasOpenPlan && !d.promptRunning, run: d.runPlan },
      { id: "agent.dryRun", category: "Agent", title: "Try a dry run (no key, no cost)", enabled: d.hasSession && !d.promptRunning, run: d.dryRun },
      { id: "agent.checkModel", category: "Agent", title: "Check the model again", enabled: d.hasSession, run: d.recheckModel },
      { id: "agent.reviewDiffs", category: "Agent", title: "Review the agent's changes", enabled: d.hasDiffs, run: d.reviewDiffs },
      { id: "agent.clearLineMarks", category: "Agent", title: "Clear the agent's line marks", enabled: d.canClearAgentLines, run: d.clearAgentLines },
      { id: "agent.verify", category: "Agent", title: "Show verification", enabled: inFolder, run: d.toggleVerification },
      { id: "view.agent", category: "View", title: "Show or hide the chat", enabled: inFolder, run: d.toggleAgent },
      { id: "view.sessions", category: "View", title: "Show or hide sessions", keys: { mod: true, shift: true, key: "s" }, enabled: inFolder, run: d.toggleSessions },
      { id: "view.explorer", category: "View", title: "Show or hide files", keys: { mod: true, key: "b" }, enabled: inFolder || !d.connected, run: d.toggleExplorer },
      {
        id: "view.focus",
        category: "View",
        title: d.focus === "agent" ? "Focus the editor" : "Focus the agent",
        keys: { mod: true, shift: true, key: "e" },
        enabled: inFolder,
        run: d.toggleFocus,
      },
      { id: "view.terminal", category: "View", title: "Show or hide the terminal", keys: { mod: true, key: "`" }, enabled: inFolder, run: d.toggleTerminal },
      { id: "view.processes", category: "View", title: "Show running processes", enabled: d.connected && d.canListProcesses, run: d.toggleProcesses },
      { id: "view.memory", category: "View", title: "Show or hide memory", enabled: inFolder, run: d.toggleMemory },
      { id: "view.extensions", category: "View", title: "Show skills, plugins, hooks and connections", enabled: inFolder, run: d.toggleExtensions },
      { id: "view.swarms", category: "View", title: "Show swarms", enabled: d.connected && d.hasSwarms, run: d.showSwarms },
      {
        id: "view.activityBar",
        category: "View",
        title: d.activityHidden ? "Show the side bar" : "Hide the side bar",
        keys: { mod: true, shift: true, key: "b" },
        enabled: d.connected,
        run: d.toggleActivityBar,
      },
      {
        id: "view.activityLabels",
        category: "View",
        title: d.activityExpanded ? "Collapse the side bar to icons" : "Expand the side bar",
        enabled: d.connected && !d.activityHidden,
        run: d.toggleActivityLabels,
      },
      {
        id: "view.theme",
        category: "View",
        title: `Change theme (now ${THEME_LABELS[d.theme]})`,
        enabled: true,
        run: () => d.setTheme(nextTheme(d.theme)),
      },
      ...THEME_PREFERENCES.map((theme) => ({
        id: `theme.${theme}`,
        category: "Theme",
        title: THEME_LABELS[theme],
        enabled: d.theme !== theme,
        run: () => d.setTheme(theme),
      })),
      { id: "settings.threads", category: "Settings", title: "Thread settings…", enabled: inFolder && d.hasThreadSettings, run: d.showThreadSettings },
      { id: "settings.apiKeys", category: "Settings", title: "API keys…", enabled: d.canManageKeys, run: d.openApiKeys },
      { id: "session.disconnect", category: "Session", title: "Disconnect", enabled: d.connected, run: d.disconnect },
      ...(d.quit ? [{ id: "app.quit", category: "Session", title: "Quit Agent Forge Studio", enabled: true, run: d.quit }] : []),
    ],
    // Every field is a flag or a handler; list them so the registry tracks them.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    Object.values(d),
  );
}
