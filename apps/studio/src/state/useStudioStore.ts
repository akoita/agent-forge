import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { NOT_CONNECTED_MESSAGE } from "../services/acpClient";
import { providerLabel } from "../components/ApiKeysDialog";
import type { ComposerHandle } from "../components/PromptComposer";
import type { ToolCallEntry } from "../components/ToolCallCard";
import { useSessionAlerts } from "../hooks/useSessionAlerts";
import { useAcpSession } from "../hooks/useAcpSession";
import { useStudioLayout } from "../hooks/useStudioLayout";
import { useTheme } from "../theme/useTheme";
import type { ACPTransport, DiffToolCallContent, RewindScope } from "../types/acp";
import type { EditorDiagnostic, PendingDiffItem, WorkspaceTransport } from "../types/workspace";
import type { ProjectHost } from "./projects";
import { normalizeWorkspacePath } from "../utils/paths";
import { latestVerificationRun } from "../utils/verification";
import { useAttribution } from "./attribution";
import { useChanges } from "./changes";
import { useMentions } from "./mentions";
import { useInlineEdit } from "./inlineEdit";
import { actionPrompt, targetContext, type AgentActionId, type EditorTarget } from "../utils/inlineEdit";
import { useFolderClient, useFollowConversation } from "./conversationFolder";
import { useAutoConnect, useConnection } from "./connection";
import { useEditorTabs } from "./editorTabs";
import { useUnsavedCheck } from "./desktopUpdates";
import { useMemoryStore } from "./memory";
import { useNotices } from "./notices";
import { useProviderKeys } from "./providerKeys";
import { useSandboxActivity } from "./sandboxActivity";
import { useSignInState } from "./signIn";
import { useSuperAgent } from "./superAgent";
import { useViews } from "./views";
import { useWorkspaceTree } from "./workspaceTree";

/** The prompt shown for a dry run; the scripted model ignores its wording. */
export const DRY_RUN_PROMPT = "Show me around this folder (dry run, no model call)";
/** What "Carry out the plan" sends after leaving Plan mode (#346). */
export const RUN_PLAN_PROMPT = "Carry out the plan, one step at a time.";
/** Mode ids of the bridge's session modes. */
export const PLAN_MODE = "plan";
const CODE_MODE = "code";

export interface StudioStoreOptions {
  client: WorkspaceTransport;
  acpClient: ACPTransport;
  diagnostics: EditorDiagnostic[];
  /** The multi-project shell, when Studio can keep several projects open. */
  host?: ProjectHost;
  /** False while this project is open in the background. */
  active?: boolean;
}

/**
 * Every Studio domain, wired together. Each domain owns its state in its own
 * hook; this only connects them where one needs another.
 */
export function useStudioStore({
  client: projectClient,
  acpClient,
  diagnostics,
  host,
  active = true,
}: StudioStoreOptions) {
  /** This store's project, or "" for the launcher that signs in and opens the first one. */
  const project = projectClient.getProject?.() ?? "";
  const { client, folder, setFolder } = useFolderClient(projectClient);
  /** This view holds the conversations that belong to no project. */
  const scratch = Boolean(project) && Boolean(host?.projects.find((p) => p.root === project)?.scratch);
  const notices = useNotices();
  const [views, viewDispatch] = useViews();
  const composerRef = useRef<ComposerHandle>(null);
  const draftStore = useRef(new Map<string, string>()).current;

  const editor = useEditorTabs(client, notices);
  const conn = useConnection(client);
  const tree = useWorkspaceTree(client, editor.syncFromDisk, conn.connected && Boolean(conn.workspaceRoot));
  const [layout, updateLayout] = useStudioLayout(
    projectClient,
    scratch ? project : conn.workspaceRoot,
    conn.connected,
    active,
  );
  const theme = useTheme(layout.theme ?? "system", active);

  const reauthenticate = useMemo(() => client.reauthenticate?.bind(client), [client]);
  const onSignedOut = useCallback(() => {
    conn.setConnected(false);
    notices.setStatus("Disconnected: Studio restarted");
  }, [conn, notices]);
  const agent = useAcpSession({
    acp: acpClient,
    onTurnCompleted: tree.loadWorkspace,
    readFileBuffer: editor.readFileBuffer,
    reauthenticate,
    onSignedOut,
  });
  // A call made while the bridge was down left an error banner: drop it once back.
  const { errorBanner, clearError } = notices;
  useEffect(() => {
    if (agent.connectionState === "connected" && errorBanner === NOT_CONNECTED_MESSAGE) clearError();
  }, [agent.connectionState, errorBanner, clearError]);
  const option = (id: string) => agent.configOptions.find((opt) => opt.id === id)?.currentValue ?? "";
  const workerProvider = option("provider");
  const workerModel = option("model");

  const reviewDiff = useCallback(
    (activeDiffId: string) =>
      viewDispatch({ type: "set", patch: { activeDiffId, reviewingDiff: true, previewOpen: false, changes: false } }),
    [viewDispatch],
  );
  const setPreviewOpen = useCallback(
    (open: boolean) =>
      viewDispatch({
        type: "set",
        patch: open ? { previewOpen: true, reviewingDiff: false, changes: false } : { previewOpen: false },
      }),
    [viewDispatch],
  );

  const memory = useMemoryStore(client, notices, tree.loadWorkspace);
  const superAgent = useSuperAgent({
    client,
    promptRunning: agent.promptRunning,
    notices,
    reloadWorkspace: tree.loadWorkspace,
    workspaceRoot: conn.connected ? conn.workspaceRoot : "",
    reviewDiff,
  });
  useSignInState({
    client: projectClient,
    conn,
    notices,
    resumeChats: agent.resumeConnection,
  });
  const sandbox = useSandboxActivity({
    client,
    active: active && conn.connected && Boolean(conn.workspaceRoot),
    setStatus: notices.setStatus,
    previewOpen: views.previewOpen,
    setPreviewOpen,
  });
  const keys = useProviderKeys(projectClient);
  const changes = useChanges({
    acp: acpClient,
    sessionId: agent.activeSessionId,
    idle: !agent.promptRunning,
    notices,
    reloadWorkspace: tree.loadWorkspace,
  });
  const attribution = useAttribution({
    acp: acpClient,
    sessionId: agent.activeSessionId,
    path: editor.activePath,
    // The review list reloads after a turn, a review or a rewind; marks follow it.
    version: changes.files,
    notices,
  });
  const mentions = useMentions({
    client,
    diagnostics,
    changes: changes.files,
    timeline: agent.timeline,
    idle: !agent.promptRunning,
  });
  /** Show the hunks to review in the editor column, at `path` when given. */
  const openChanges = useCallback(
    (path: string | null = null) => {
      viewDispatch({
        type: "set",
        patch: { changes: true, changesFocus: path, reviewingDiff: false, previewOpen: false },
      });
      void changes.load();
    },
    [changes, viewDispatch],
  );

  const inlineEdit = useInlineEdit({
    notices,
    promptRunning: agent.promptRunning,
    submitPrompt: agent.submitPrompt,
    loadChanges: changes.load,
    review: changes.review,
    openChanges,
  });

  /** An agent action from the editor's context menu or its shortcut (#343). */
  const runAgentAction = useCallback(
    (action: AgentActionId, target: EditorTarget) => {
      if (action === "inlineEdit") {
        inlineEdit.open(target);
        return;
      }
      viewDispatch({ type: "set", patch: { agent: true } });
      if (action === "ask") {
        requestAnimationFrame(() => composerRef.current?.attach(targetContext(target)));
        return;
      }
      if (agent.promptRunning) {
        notices.setStatus("The agent is busy; try again when the turn ends");
        return;
      }
      const { text, context } = actionPrompt(action, target, diagnostics);
      void agent.submitPrompt(text, [], {}, context);
    },
    [agent, diagnostics, inlineEdit, notices, viewDispatch],
  );

  // A thread the Super-Agent just started shows as its card at once, not at the next poll.
  const threadsStarted = agent.timeline.filter(
    (entry) => entry.kind === "tool" && entry.title === "start_thread" && entry.status === "completed",
  ).length;
  const loadThreads = superAgent.load;
  useEffect(() => {
    if (threadsStarted > 0) void loadThreads();
  }, [loadThreads, threadsStarted]);

  const { submitPrompt, recheckModel, changeConfigOption, configOptions } = agent;
  const planMode = configOptions.find((option) => option.id === "mode")?.currentValue === PLAN_MODE;

  /** Switch between Plan mode and Code mode (#346). */
  const togglePlanMode = useCallback(() => {
    viewDispatch({ type: "set", patch: { agent: true } });
    void changeConfigOption("mode", planMode ? CODE_MODE : PLAN_MODE);
  }, [changeConfigOption, planMode, viewDispatch]);

  /** Leave Plan mode and ask the agent to follow the plan. */
  const runPlan = useCallback(async () => {
    viewDispatch({ type: "set", patch: { agent: true } });
    if (planMode) await changeConfigOption("mode", CODE_MODE);
    void submitPrompt(RUN_PLAN_PROMPT, []);
  }, [changeConfigOption, planMode, submitPrompt, viewDispatch]);

  const runDryRun = useCallback(() => {
    viewDispatch({ type: "set", patch: { agent: true } });
    void submitPrompt(DRY_RUN_PROMPT, [], { dryRun: true });
  }, [submitPrompt, viewDispatch]);

  /** Save unsaved edits before the folder they belong to leaves the screen. */
  const saveDirtyTabs = useCallback(async () => {
    for (const tab of editor.tabs) {
      if (!tab.dirty) continue;
      try {
        await client.writeFile(tab.path, tab.content);
        editor.dispatch({ type: "saved", path: tab.path, content: tab.content });
      } catch (err) {
        notices.reportError(err, `Failed to save ${tab.path}`);
        throw err;
      }
    }
  }, [client, editor, notices]);

  const deletedFolderRef = useRef("");
  useFollowConversation({
    scratch,
    activeFolder: agent.activeFolder,
    folder,
    enter: (next) => {
      if (folder && folder !== deletedFolderRef.current) void saveDirtyTabs().catch(() => undefined);
      editor.dispatch({ type: "reset" });
      superAgent.reset();
      memory.reset();
      mentions.resetSymbols();
      tree.reset();
      viewDispatch({
        type: "set",
        patch: { reviewingDiff: false, activeDiffId: null, changes: false, previewOpen: false },
      });
      setFolder(next);
      conn.setWorkspaceRoot(next);
    },
    load: () => {
      void tree.loadWorkspace().catch((err) => notices.reportError(err, "Failed to load the conversation's files."));
      void memory.load();
      void superAgent.load();
    },
  });

  // How many "start without a project" requests this view has answered; null until it has a conversation.
  const scratchStarts = host?.scratchStarts ?? 0;
  const scratchStartsRef = useRef(scratchStarts);
  scratchStartsRef.current = scratchStarts;
  const [scratchHandled, setScratchHandled] = useState<number | null>(null);

  // The bridge keeps what is on screen, so a reload or a restart opens it again.
  const lastSessionRef = useRef<string | undefined>(undefined);
  lastSessionRef.current = host?.projects.find((p) => p.root === project)?.session;
  const online = conn.connected && agent.connectionState === "connected";
  useEffect(() => {
    if (!project || !online || !agent.activeSessionId) return;
    // An older bridge has no such route: a restart then opens nothing by itself.
    void projectClient.projectShown?.(agent.activeSessionId, active).catch(() => undefined);
  }, [active, agent.activeSessionId, online, project, projectClient]);

  /** Once the folder's files are loaded: open the agent and start a conversation there. */
  const enterFolder = useCallback(
    async (root: string) => {
      viewDispatch({ type: "set", patch: { agent: true } });
      if (!scratch) {
        void memory.load();
        void superAgent.load();
      }
      try {
        const starts = scratchStartsRef.current;
        await agent.startSessionFlow(root, { fresh: scratch && starts > 0, session: lastSessionRef.current });
        setScratchHandled(starts);
        if (scratch) requestAnimationFrame(() => composerRef.current?.focus());
      } catch (err) {
        agent.setAgentError(err instanceof Error ? err.message : "Failed to connect ACP session.");
      }
    },
    [agent, memory, scratch, superAgent, viewDispatch],
  );

  /** Start a conversation without a project. Errors reach the caller. */
  const startScratch = useCallback(async () => {
    if (!host?.startScratch) return;
    await host.startScratch();
    viewDispatch({ type: "set", patch: { folderPicker: false } });
  }, [host, viewDispatch]);

  // Asked again while the scratch view is open: start another conversation,
  // unless the one on screen is still empty.
  const { createNewSession, timeline } = agent;
  useEffect(() => {
    if (!scratch || scratchHandled === null || scratchHandled === scratchStarts) return;
    setScratchHandled(scratchStarts);
    viewDispatch({ type: "set", patch: { agent: true } });
    if (timeline.length > 0) void createNewSession();
  }, [createNewSession, scratch, scratchHandled, scratchStarts, timeline.length, viewDispatch]);

  const finishConnect = useCallback(
    async (authenticate: () => Promise<boolean>) => {
      conn.setConnecting(true);
      notices.clearError();
      try {
        if (!(await authenticate())) {
          notices.setStatus("Disconnected");
          return;
        }
        if (host && !project) {
          // The launcher only signs in. Open projects get a view each. With none
          // open, Studio starts a conversation that needs no project, so there is
          // a prompt box to type in at once.
          const listed = await host.refresh();
          if (listed.projects.length > 0) return;
          if (host.startScratch) {
            try {
              await host.startScratch();
              return;
            } catch (err) {
              notices.reportError(err, "Failed to start a conversation.");
            }
          }
          // Otherwise the welcome screen suggests a folder without blocking the UI.
          conn.setConnected(true);
          void keys.load();
          notices.setStatus("Connected. Open a folder to start.");
          return;
        }
        void keys.load();
        if (scratch) {
          // Files, memory and threads load once a conversation, and so its folder, is on screen.
          conn.setConnected(true);
          notices.setStatus("");
          await enterFolder(project);
          return;
        }
        const root = client.getWorkspaceRoot?.() ?? "";
        conn.setWorkspaceRoot(root);
        if (!root && client.openWorkspace) {
          // Studio started without a folder: the welcome screen suggests one,
          // and the rest of the UI stays usable until the user picks it.
          conn.setConnected(true);
          notices.setStatus("Connected. Open a folder to start.");
          return;
        }
        await tree.loadWorkspace();
        conn.setConnected(true);
        notices.setStatus("");
        await enterFolder(root);
      } catch (err) {
        notices.reportError(err, "Failed to connect.");
        notices.setStatus("Connection failed");
      } finally {
        conn.setConnecting(false);
      }
    },
    [client, conn, enterFolder, host, keys, notices, project, scratch, tree, viewDispatch],
  );

  const connectWithToken = useCallback(
    (token: string) =>
      finishConnect(async () => {
        await projectClient.connectWithToken(token);
        return true;
      }),
    [finishConnect, projectClient],
  );
  useAutoConnect(projectClient, connectWithToken, finishConnect);

  /** Forget everything tied to the open folder. */
  const clearFolderState = useCallback(() => {
    agent.reset();
    editor.dispatch({ type: "reset" });
    superAgent.reset();
    memory.reset();
    changes.reset();
    mentions.resetSymbols();
    viewDispatch({ type: "set", patch: { reviewingDiff: false, activeDiffId: null, terminal: false, changes: false } });
  }, [agent, changes, editor, memory, mentions, superAgent, viewDispatch]);

  const openWorkspace = useCallback(
    async (path: string, create: boolean) => {
      if (!client.openWorkspace) return;
      conn.setOpeningWorkspace(true);
      if (host) {
        // Other projects stay open; the shell adds this one and shows it.
        try {
          const root = await host.open(path, create);
          // The conversation Studio opened by itself steps aside if nothing was written in it.
          const unused = agent.timeline.length === 0 && ![...draftStore.values()].some((text) => text.trim());
          if (scratch && unused && root !== project) await host.close(project);
          viewDispatch({ type: "set", patch: { folderPicker: false } });
        } finally {
          conn.setOpeningWorkspace(false);
        }
        return;
      }
      try {
        // Errors propagate to the picker, which shows them next to the path.
        const root = await client.openWorkspace(path, create);
        clearFolderState();
        conn.setWorkspaceRoot(root);
        viewDispatch({ type: "set", patch: { folderPicker: false } });
        notices.clearError();
        await tree.loadWorkspace();
        notices.setStatus(`Opened ${root}`);
        await enterFolder(root);
      } finally {
        conn.setOpeningWorkspace(false);
      }
    },
    [agent, clearFolderState, client, conn, draftStore, enterFolder, host, notices, project, scratch, tree, viewDispatch],
  );

  /** Delete a session; its own folder, and unsaved edits in it, go with it. */
  const deleteSession = useCallback(
    async (sessionId: string) => {
      const info = agent.sessions.find((item) => item.sessionId === sessionId);
      if (scratch && sessionId === agent.activeSessionId) deletedFolderRef.current = folder;
      if (await agent.deleteSession(sessionId)) notices.setStatus(`Deleted “${info?.title || "Untitled session"}”`);
      else deletedFolderRef.current = "";
    },
    [agent, folder, notices, scratch],
  );

  /** Carry on the picked conversation in the project at `path`. Errors reach the dialog. */
  const moveSession = useCallback(
    async (path: string, create: boolean) => {
      const sessionId = views.movingSession;
      if (!sessionId || !host) return;
      conn.setOpeningWorkspace(true);
      try {
        if (sessionId === agent.activeSessionId) await saveDirtyTabs();
        const target = create ? ((await projectClient.openWorkspace?.(path, true)) ?? path) : path;
        const moved = await agent.moveSession(sessionId, target).catch(async (err: unknown) => {
          // The folder was only opened to be created: leave no tab behind.
          if (create) await projectClient.closeProject?.(target).catch(() => undefined);
          throw err;
        });
        viewDispatch({ type: "set", patch: { folderPicker: false, movingSession: null } });
        await host.openSession(moved.cwd, sessionId);
      } finally {
        conn.setOpeningWorkspace(false);
      }
    },
    [agent, conn, host, projectClient, saveDirtyTabs, viewDispatch, views.movingSession],
  );

  // A conversation that moved into this project: show it once the view has its own.
  const request = host?.sessionRequest ?? null;
  const [requestHandled, setRequestHandled] = useState(0);
  const { openSession } = agent;
  useEffect(() => {
    if (!request || request.root !== project || request.id === requestHandled || !agent.activeSessionId) return;
    setRequestHandled(request.id);
    viewDispatch({ type: "set", patch: { agent: true } });
    void openSession(request.sessionId);
  }, [agent.activeSessionId, openSession, project, request, requestHandled, viewDispatch]);

  const disconnect = useCallback(async () => {
    agent.reset();
    await client.logout();
    clearFolderState();
    conn.setConnected(false);
    conn.setWorkspaceRoot("");
    keys.reset();
    tree.reset();
    viewDispatch({ type: "reset" });
    notices.setStatus("Disconnected");
    host?.disconnected();
  }, [agent, clearFolderState, client, conn, host, keys, notices, tree, viewDispatch]);

  const refresh = useCallback(async () => {
    notices.clearError();
    try {
      await tree.loadWorkspace();
      notices.setStatus("Workspace refreshed");
    } catch (err) {
      notices.reportError(err, "Failed to refresh workspace.");
    }
  }, [notices, tree]);

  /** Open a file in the editor column, leaving any diff review or preview. */
  const showFile = useCallback(
    (path: string, line: number | null = null) => {
      viewDispatch({ type: "showFiles" });
      void editor.openFile(path, line);
    },
    [editor, viewDispatch],
  );
  const openAgentLocation = useCallback(
    (rawPath: string, line: number | null) => {
      const path = normalizeWorkspacePath(rawPath, client.getWorkspaceRoot?.() ?? "");
      if (path) showFile(path, line);
    },
    [client, showFile],
  );
  const openAgentDiff = useCallback(
    (block: DiffToolCallContent, entry: ToolCallEntry) => {
      const path = normalizeWorkspacePath(block.path, client.getWorkspaceRoot?.() ?? "");
      if (changes.enabled) {
        openChanges(path);
        return;
      }
      viewDispatch({ type: "set", patch: { activeDiffId: `${entry.toolCallId}:${path}`, reviewingDiff: true } });
    },
    [changes.enabled, client, openChanges, viewDispatch],
  );

  const saveActive = useCallback(async () => {
    if (await editor.saveActive()) {
      await tree.refreshGit().catch(() => undefined);
      void attribution.load();
    }
  }, [attribution, editor, tree]);

  /** Open the agent chat at turn `turn`'s receipt. */
  const showReceipt = useCallback(
    (turn: number) => {
      viewDispatch({ type: "set", patch: { agent: true } });
      requestAnimationFrame(() => {
        const card = document.querySelector<HTMLElement>(`[data-receipt-turn="${turn}"]`);
        if (!card) {
          notices.setStatus(`Turn ${turn}'s receipt is not in this view; receipts are shown as turns end`);
          return;
        }
        card.scrollIntoView?.({ block: "center" });
        card.classList.add("is-flashing");
        window.setTimeout(() => card.classList.remove("is-flashing"), 1600);
      });
    },
    [notices, viewDispatch],
  );

  const allDiffs = useMemo(() => [...agent.diffs, ...superAgent.diffs], [agent.diffs, superAgent.diffs]);
  const writeDiff = useCallback(
    async (diff: PendingDiffItem, apply: boolean) => {
      conn.setApplyingDiff(true);
      notices.clearError();
      const content = apply ? diff.newText : diff.oldText;
      try {
        await client.writeFile(diff.path, content);
        agent.markDiffApplied(diff.id, apply);
        editor.dispatch({ type: "written", path: diff.path, content });
        await tree.loadWorkspace();
        notices.setStatus(apply ? `Applied diff to ${diff.path}` : `Reverted diff on ${diff.path}`);
      } catch (err) {
        notices.reportError(err, apply ? `Failed to apply diff to ${diff.path}` : `Failed to undo diff on ${diff.path}`);
      } finally {
        conn.setApplyingDiff(false);
      }
    },
    [agent, client, conn, editor, notices, tree],
  );

  const missingKey = useMemo(() => {
    const status = keys.providers.find((p) => p.provider === workerProvider);
    if (!status || status.source !== null) return null;
    return { provider: status.provider, label: providerLabel(status.provider), envVar: status.envVar, note: status.keyNote };
  }, [keys.providers, workerProvider]);
  const keylessProviders = useMemo(
    () => new Set(keys.providers.filter((p) => p.source === null).map((p) => p.provider)),
    [keys.providers],
  );
  const openApiKeys = useCallback(
    (provider?: string) => viewDispatch({ type: "set", patch: { apiKeys: { open: true, provider } } }),
    [viewDispatch],
  );
  const closeApiKeys = useCallback(() => {
    viewDispatch({ type: "set", patch: { apiKeys: { open: false } } });
    // A key added or replaced in the dialog may fix the model; check it again.
    recheckModel();
  }, [recheckModel, viewDispatch]);

  const focusPrompt = useCallback(() => {
    viewDispatch({ type: "set", patch: { agent: true } });
    requestAnimationFrame(() => composerRef.current?.focus());
  }, [viewDispatch]);
  const setDraft = useCallback(
    (text: string) => {
      viewDispatch({ type: "set", patch: { agent: true } });
      requestAnimationFrame(() => composerRef.current?.setDraft(text));
    },
    [viewDispatch],
  );

  /** Hand the next message to the other agent; the draft, panels and scroll stay as they are. */
  const { turnRole, setTurnRole } = agent;
  const switchAgent = useCallback(() => {
    setTurnRole(turnRole === "supervisor" ? "agent" : "supervisor");
    focusPrompt();
  }, [focusPrompt, setTurnRole, turnRole]);

  const rewindTurn = useCallback(
    async (turn: number, scope: RewindScope) => {
      const result = await agent.rewindTurn(turn, scope);
      if (!result) return;
      const files = (result.restored?.length ?? 0) + (result.deleted?.length ?? 0);
      const parts = [
        scope !== "conversation" ? `${files} file${files === 1 ? "" : "s"} restored` : "",
        scope !== "code" ? `conversation back to turn ${turn - 1}` : "",
      ].filter(Boolean);
      notices.setStatus(`Rewound turn ${turn}: ${parts.join(", ")}`);
      if (result.prompt) setDraft(result.prompt);
      void tree.loadWorkspace();
      void changes.load();
    },
    [agent, changes, notices, setDraft, tree],
  );

  const forkTurn = useCallback(
    async (turn: number, code: boolean) => {
      const result = await agent.forkSession(turn, code);
      if (!result) return;
      const files = result.restored.length + result.deleted.length;
      const filesNote =
        result.code === "restored"
          ? `, ${files} file${files === 1 ? "" : "s"} put back to that turn`
          : result.code === "kept"
            ? ", files left as they are"
            : "";
      notices.setStatus(`Forked turn ${turn} into “${result.title}”${filesNote}`);
      void tree.loadWorkspace();
      void changes.load();
    },
    [agent, changes, notices, tree],
  );

  const [merging, setMerging] = useState(false);
  const [mergeBlocked, setMergeBlocked] = useState<{ detail: string; files: string[] } | null>(null);
  useEffect(() => setMergeBlocked(null), [agent.activeSessionId]);
  /** Merge the open worktree session into the user's branch (#345). */
  const mergeSession = useCallback(async () => {
    setMerging(true);
    setMergeBlocked(null);
    try {
      const result = await agent.mergeSession();
      if (!result) return;
      if (result.status === "merged" || result.status === "no_changes") {
        notices.setStatus(
          result.status === "merged"
            ? `Merged ${result.branch} into ${result.targetBranch}. This session now works in your folder.`
            : `Nothing to merge from ${result.branch}. This session now works in your folder.`,
        );
        void tree.loadWorkspace();
      } else {
        setMergeBlocked({ detail: result.detail || `The merge did not complete (${result.status}).`, files: result.files });
      }
      void changes.load();
    } finally {
      setMerging(false);
    }
  }, [agent, changes, notices, tree]);
  const loadReceipts = useCallback(
    async (sessionId: string) =>
      acpClient.sessionReceipts ? (await acpClient.sessionReceipts(sessionId)).turns : [],
    [acpClient],
  );

  const activeSessionTitle =
    agent.sessions.find((s) => s.sessionId === agent.activeSessionId)?.title || "Agent session";
  const alerts = useSessionAlerts({
    runningIds: agent.runningSessionIds,
    waiting: agent.totalPendingPermissions,
    sessionTitle: activeSessionTitle,
    describe: (id) => {
      const info = agent.sessions.find((s) => s.sessionId === id);
      return { title: info?.title || "Agent session", failed: info?._meta?.outcome === "failed" };
    },
    wanted: Boolean(layout.notifications),
    setWanted: (on) => updateLayout({ notifications: on }),
  });

  const verificationRun = useMemo(() => latestVerificationRun(agent.timeline), [agent.timeline]);

  // Tell the shell what this project's agents are doing and have proven, for its tab.
  const runningCount = agent.runningSessionIds.length;
  const waitingCount = agent.totalPendingPermissions;
  const proofStatus = !verificationRun
    ? null
    : verificationRun.running
      ? "running"
      : verificationRun.exitCode === 0
        ? "passed"
        : verificationRun.exitCode === null
          ? null
          : "failed";
  const proofCommand = verificationRun?.command ?? "";
  const { dirtyPaths } = editor;
  useUnsavedCheck(
    useCallback(
      () => dirtyPaths.size > 0 || [...draftStore.values()].some((draft) => draft.trim() !== ""),
      [dirtyPaths, draftStore],
    ),
  );
  const toReview = changes.enabled ? changes.files.length : 0;
  const sessionTitle = agent.activeSessionId ? activeSessionTitle : "";
  useEffect(() => {
    if (!host || !project) return;
    host.report(project, {
      running: runningCount,
      waiting: waitingCount,
      session: sessionTitle,
      proof: proofStatus ? { status: proofStatus, command: proofCommand } : null,
      toReview,
    });
  }, [host, project, proofCommand, proofStatus, runningCount, sessionTitle, toReview, waitingCount]);
  const activeDiagnostics = useMemo(
    () => (editor.activePath ? diagnostics.filter((d) => d.path === editor.activePath) : []),
    [diagnostics, editor.activePath],
  );

  return {
    client,
    host,
    project,
    active,
    notices,
    views,
    viewDispatch,
    composerRef,
    draftStore,
    conn,
    editor,
    tree,
    layout,
    updateLayout,
    theme,
    agent,
    workerProvider,
    workerModel,
    memory,
    superAgent,
    sandbox,
    keys,
    changes,
    openChanges,
    attribution,
    showReceipt,
    mentions: mentions.provider,
    inlineEdit,
    runAgentAction,
    setEditorSelection: mentions.setSelection,
    setTerminalReader: mentions.setTerminalReader,
    diagnostics,
    activeDiagnostics,
    verificationRun,
    allDiffs,
    missingKey,
    keylessProviders,
    runDryRun,
    planMode,
    togglePlanMode,
    runPlan,
    connectWithToken,
    openWorkspace,
    scratch,
    startScratch: host?.startScratch ? startScratch : undefined,
    deleteSession,
    moveSession,
    canMove: scratch && agent.canMove && Boolean(host),
    disconnect,
    refresh,
    showFile,
    openAgentLocation,
    openAgentDiff,
    saveActive,
    writeDiff,
    openApiKeys,
    closeApiKeys,
    focusPrompt,
    switchAgent,
    setDraft,
    rewindTurn,
    forkTurn,
    alerts,
    mergeSession,
    merging,
    mergeBlocked,
    loadReceipts,
  };
}

export type StudioStore = ReturnType<typeof useStudioStore>;
