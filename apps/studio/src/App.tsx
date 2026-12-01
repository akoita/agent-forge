import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AgentPanel } from "./components/AgentPanel";
import { ApiKeysDialog, providerLabel } from "./components/ApiKeysDialog";
import { CodeEditorPane, type EditorRenderer } from "./components/CodeEditorPane";
import { MarkdownPreview } from "./components/MarkdownPreview";
import { ConnectBar } from "./components/ConnectBar";
import { DiagnosticsBar } from "./components/DiagnosticsBar";
import type { ComposerHandle } from "./components/PromptComposer";
import { DiffReviewPane, type DiffRenderer } from "./components/DiffReviewPane";
import { FileExplorer } from "./components/FileExplorer";
import { MemoryPanel } from "./components/MemoryPanel";
import { PreviewPane, type PreviewTarget } from "./components/PreviewPane";
import { ResizeHandle } from "./components/ResizeHandle";
import { ProcessesTray } from "./components/ProcessesTray";
import { VerificationPanel } from "./components/VerificationPanel";
import { latestVerificationRun } from "./utils/verification";
import { QuickOpenModal } from "./components/QuickOpenModal";
import { SuperAgentPanel } from "./components/SuperAgentPanel";
import { TabBar } from "./components/TabBar";
import { TerminalPanel } from "./components/TerminalPanel";
import { WorkspacePicker } from "./components/WorkspacePicker";
import { WelcomeScreen } from "./components/WelcomeScreen";
import { CommandPalette, ShortcutsView } from "./components/CommandPalette";
import { useStudioActions } from "./hooks/useStudioActions";
import { actionForEvent, collectHistory, type HistoryItem } from "./utils/actions";
import type { ToolCallEntry } from "./components/ToolCallCard";
import { useAcpSession } from "./hooks/useAcpSession";
import { WebSocketACPClient, type WebSocketConstructor } from "./services/acpClient";
import { HttpWorkspaceClient } from "./services/workspaceClient";
import type { ACPTransport, DiffToolCallContent } from "./types/acp";
import type {
  EditorDiagnostic,
  GitStatusEntry,
  MarkdownViewMode,
  MemoryEntry,
  OpenTab,
  ProviderKeyStatus,
  PendingDiffItem,
  BackgroundProcess,
  PreviewPort,
  SuperThreadDetail,
  ThreadsResponse,
  TreeEntry,
  WorkspaceTransport,
} from "./types/workspace";
import { detectLanguage } from "./utils/fuzzy";

/** How often the threads list refreshes while a thread works, and while all are idle. */
const THREADS_POLL_ACTIVE_MS = 1500;
const THREADS_POLL_IDLE_MS = 8000;
const PREVIEW_POLL_MS = 4000;

/**
 * Width of the file pane beside the agent, in percent of the main row. It is
 * kept in memory only: Studio writes nothing to browser storage.
 */
const EDITOR_WIDTH_DEFAULT = 40;
const EDITOR_WIDTH_MIN = 20;
const EDITOR_WIDTH_MAX = 70;

export interface StudioAppProps {
  transport?: WorkspaceTransport;
  acpTransport?: ACPTransport;
  /** Connection for the Super-Agent chat. Defaults to its own WebSocket client. */
  superAcpTransport?: ACPTransport;
  initialDiagnostics?: EditorDiagnostic[];
  editorRenderer?: EditorRenderer;
  diffRenderer?: DiffRenderer;
  terminalWsFactory?: WebSocketConstructor;
}

/** The prompt shown for a dry run; the scripted model ignores its wording. */
const DRY_RUN_PROMPT = "Show me around this folder (dry run, no model call)";

function normalizeWorkspacePath(rawPath: string, workspaceRoot: string): string {
  const cleaned = rawPath.replaceAll("\\", "/").trim();
  if (cleaned.startsWith("/workspace/")) {
    return cleaned.slice("/workspace/".length);
  }
  const normalizedRoot = workspaceRoot.replaceAll("\\", "/").replace(/\/+$/, "");
  if (normalizedRoot && cleaned.startsWith(`${normalizedRoot}/`)) {
    return cleaned.slice(normalizedRoot.length + 1);
  }
  return cleaned.replace(/^\/+/, "");
}

/** Read `#token=...` from the address bar once and remove it so it is never kept. */
function takeFragmentToken(): string {
  if (typeof window === "undefined") {
    return "";
  }
  const params = new URLSearchParams(window.location.hash.replace(/^#/, ""));
  const token = params.get("token")?.trim() ?? "";
  if (token) {
    params.delete("token");
    const rest = params.toString();
    const cleanUrl = `${window.location.pathname}${window.location.search}${rest ? `#${rest}` : ""}`;
    window.history.replaceState(null, "", cleanUrl);
  }
  return token;
}

export function StudioApp({
  transport,
  acpTransport,
  superAcpTransport,
  initialDiagnostics = [],
  editorRenderer,
  diffRenderer,
  terminalWsFactory,
}: StudioAppProps) {
  const client = useMemo(() => transport ?? new HttpWorkspaceClient(), [transport]);
  const acpClient = useMemo(() => acpTransport ?? new WebSocketACPClient(), [acpTransport]);
  // The Super-Agent chat has its own connection, so its turns never block the Agent's.
  const superAcpClient = useMemo(
    () => superAcpTransport ?? acpTransport ?? new WebSocketACPClient(),
    [superAcpTransport, acpTransport],
  );

  const [connected, setConnected] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [applyingDiff, setApplyingDiff] = useState(false);
  const [errorBanner, setErrorBanner] = useState("");
  const [statusMessage, setStatusMessage] = useState("Disconnected");

  const [entries, setEntries] = useState<TreeEntry[]>([]);
  const [branch, setBranch] = useState("");
  const [gitEntries, setGitEntries] = useState<GitStatusEntry[]>([]);
  const [tabs, setTabs] = useState<OpenTab[]>([]);
  const [activePath, setActivePath] = useState<string | null>(null);
  const [focusLine, setFocusLine] = useState<number | null>(null);
  const [quickOpenVisible, setQuickOpenVisible] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [agentPanelOpen, setAgentPanelOpen] = useState(false);
  const [memoryPanelOpen, setMemoryPanelOpen] = useState(false);
  const [terminalOpen, setTerminalOpen] = useState(false);
  const [activeDiffId, setActiveDiffId] = useState<string | null>(null);
  const [reviewingDiff, setReviewingDiff] = useState(false);
  const [preview, setPreview] = useState<PreviewTarget | null>(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [memoryPath, setMemoryPath] = useState(".agent-forge/memory.md");
  // One view for every Markdown tab; opening a README shows it rendered first.
  const [markdownView, setMarkdownView] = useState<MarkdownViewMode>("preview");
  const [editorScrollRatio, setEditorScrollRatio] = useState<number | null>(null);
  const [memoryEntries, setMemoryEntries] = useState<MemoryEntry[]>([]);
  const [memoryLoading, setMemoryLoading] = useState(false);
  /** What the chat slot shows: the coding Agent or the Super-Agent. */
  const [chatMode, setChatMode] = useState<"agent" | "super">("agent");
  const [threadsState, setThreadsState] = useState<ThreadsResponse | null>(null);
  const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null);
  const [threadDetail, setThreadDetail] = useState<SuperThreadDetail | null>(null);
  const [threadBusy, setThreadBusy] = useState(false);
  const [superDiffs, setSuperDiffs] = useState<PendingDiffItem[]>([]);
  const [diagnostics] = useState<EditorDiagnostic[]>(initialDiagnostics);
  const composerRef = useRef<ComposerHandle>(null);
  const mainRowRef = useRef<HTMLDivElement>(null);
  const [editorWidth, setEditorWidth] = useState(EDITOR_WIDTH_DEFAULT);
  const [verificationOpen, setVerificationOpen] = useState(false);
  const draftStore = useRef(new Map<string, string>()).current;
  const [workspaceRoot, setWorkspaceRoot] = useState("");
  const [workspacePickerOpen, setWorkspacePickerOpen] = useState(false);
  const [providerKeys, setProviderKeys] = useState<ProviderKeyStatus[]>([]);
  const [keyStorePath, setKeyStorePath] = useState("");
  const [apiKeysDialog, setApiKeysDialog] = useState<{ open: boolean; provider?: string }>({
    open: false,
  });
  const [openingWorkspace, setOpeningWorkspace] = useState(false);

  const tabsRef = useRef<OpenTab[]>([]);
  useEffect(() => {
    tabsRef.current = tabs;
  }, [tabs]);

  // Re-read open tabs so the editor shows files the agent (or anything else) changed
  // on disk. Clean tabs take the new content; dirty tabs keep the user's edits and
  // record the disk version so the editor can offer to resolve the conflict.
  const syncTabsFromDisk = useCallback(
    async (onlyPaths?: ReadonlySet<string>) => {
      const targets = tabsRef.current.filter(
        (tab) => !tab.loading && (!onlyPaths || onlyPaths.has(tab.path)),
      );
      if (targets.length === 0) {
        return;
      }
      const results = await Promise.allSettled(targets.map((tab) => client.readFile(tab.path)));
      const fresh = new Map<string, string>();
      results.forEach((result, idx) => {
        if (result.status === "fulfilled") {
          fresh.set(targets[idx].path, result.value.content);
        }
      });
      if (fresh.size === 0) {
        return;
      }
      setTabs((prev) =>
        prev.map((tab) => {
          const disk = fresh.get(tab.path);
          if (disk === undefined || disk === tab.savedContent) {
            return tab;
          }
          if (!tab.dirty) {
            return { ...tab, content: disk, savedContent: disk, diskContent: undefined };
          }
          return disk === tab.content
            ? { ...tab, savedContent: disk, dirty: false, diskContent: undefined }
            : { ...tab, diskContent: disk };
        }),
      );
    },
    [client],
  );

  const loadWorkspace = useCallback(async () => {
    const [treeEntries, gitStatus] = await Promise.all([
      client.listTree("", 6),
      client.getGitStatus(),
    ]);
    setEntries(treeEntries);
    setBranch(gitStatus.branch);
    setGitEntries(gitStatus.entries);
    await syncTabsFromDisk();
  }, [client, syncTabsFromDisk]);

  const readFileBuffer = useCallback(
    (rawPath: string): string | null => {
      const root = client.getWorkspaceRoot?.() ?? "";
      const relPath = normalizeWorkspacePath(rawPath, root);
      // Only unsaved edits override the file on disk; a clean tab may be stale.
      const match = tabsRef.current.find((tab) => tab.path === relPath && tab.dirty);
      return match ? match.content : null;
    },
    [client],
  );

  const acpSession = useAcpSession({
    acp: acpClient,
    onTurnCompleted: loadWorkspace,
    readFileBuffer,
  });
  // The Super-Agent chat: same hook, supervisor role, its own connection.
  const superSession = useAcpSession({
    acp: superAcpClient,
    onTurnCompleted: loadWorkspace,
    role: "supervisor",
  });
  const superStartedFor = useRef<string | null>(null);
  const verificationRun = useMemo(() => latestVerificationRun(acpSession.timeline), [acpSession.timeline]);
  const { submitPrompt } = acpSession;
  const runDryRun = useCallback(() => {
    setAgentPanelOpen(true);
    setChatMode("agent");
    void submitPrompt(DRY_RUN_PROMPT, [], { dryRun: true });
  }, [submitPrompt]);

  const loadProviderKeys = useCallback(async () => {
    if (!client.listProviderKeys) {
      return;
    }
    try {
      const data = await client.listProviderKeys();
      setProviderKeys(data.providers);
      setKeyStorePath(data.storePath);
    } catch {
      // An older bridge without key routes: leave key management hidden.
      setProviderKeys([]);
    }
  }, [client]);

  const applyKeyStatus = useCallback((status: ProviderKeyStatus) => {
    setProviderKeys((prev) => prev.map((p) => (p.provider === status.provider ? status : p)));
  }, []);

  const handleSaveProviderKey = useCallback(
    async (provider: string, key: string) => {
      if (!client.saveProviderKey) {
        throw new Error("This bridge cannot save API keys.");
      }
      const result = await client.saveProviderKey(provider, key);
      applyKeyStatus(result.status);
      return result.check;
    },
    [applyKeyStatus, client],
  );

  const handleTestProviderKey = useCallback(
    async (provider: string) => {
      if (!client.testProviderKey) {
        throw new Error("This bridge cannot test API keys.");
      }
      const result = await client.testProviderKey(provider);
      applyKeyStatus(result.status);
      return result.check;
    },
    [applyKeyStatus, client],
  );

  const handleRemoveProviderKey = useCallback(
    async (provider: string) => {
      if (!client.removeProviderKey) {
        throw new Error("This bridge cannot remove API keys.");
      }
      const result = await client.removeProviderKey(provider);
      applyKeyStatus(result.status);
    },
    [applyKeyStatus, client],
  );

  const loadMemory = useCallback(async () => {
    if (!client.listMemory) {
      return;
    }
    setMemoryLoading(true);
    try {
      const resp = await client.listMemory();
      setMemoryPath(resp.path || ".agent-forge/memory.md");
      setMemoryEntries(resp.entries);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to load repository memory.");
    } finally {
      setMemoryLoading(false);
    }
  }, [client]);

  const handleAddMemory = useCallback(
    async (text: string, category: string) => {
      if (!client.addMemory) {
        return;
      }
      setMemoryLoading(true);
      try {
        const resp = await client.addMemory(text, category);
        setMemoryEntries(resp.entries);
        await loadWorkspace();
      } catch (err) {
        setErrorBanner(err instanceof Error ? err.message : "Failed to add memory entry.");
      } finally {
        setMemoryLoading(false);
      }
    },
    [client, loadWorkspace],
  );

  const handleRemoveMemory = useCallback(
    async (entryId: string) => {
      if (!client.removeMemory) {
        return;
      }
      setMemoryLoading(true);
      try {
        const resp = await client.removeMemory(entryId);
        setMemoryEntries(resp.entries);
        await loadWorkspace();
      } catch (err) {
        setErrorBanner(err instanceof Error ? err.message : "Failed to remove memory entry.");
      } finally {
        setMemoryLoading(false);
      }
    },
    [client, loadWorkspace],
  );

  const handleClearMemory = useCallback(async () => {
    if (!client.clearMemory) {
      return;
    }
    setMemoryLoading(true);
    try {
      const resp = await client.clearMemory();
      setMemoryEntries(resp.entries);
      await loadWorkspace();
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to clear memory.");
    } finally {
      setMemoryLoading(false);
    }
  }, [client, loadWorkspace]);

  const loadThreads = useCallback(async () => {
    if (!client.listThreads) {
      return;
    }
    try {
      setThreadsState(await client.listThreads());
    } catch {
      // The list refreshes on its own; a missed poll is not worth a banner.
    }
  }, [client]);

  const loadThreadDetail = useCallback(
    async (threadId: string) => {
      if (!client.getThread) {
        return;
      }
      try {
        setThreadDetail(await client.getThread(threadId));
      } catch (err) {
        setErrorBanner(err instanceof Error ? err.message : "Failed to load the thread.");
      }
    },
    [client],
  );

  const runThreadAction = useCallback(
    async (
      threadId: string,
      action: ((id: string) => Promise<ThreadsResponse>) | undefined,
      done: string,
    ) => {
      if (!action) {
        return;
      }
      setThreadBusy(true);
      setErrorBanner("");
      try {
        const next = await action.call(client, threadId);
        setThreadsState(next);
        setStatusMessage(done);
        await loadThreadDetail(threadId);
      } catch (err) {
        setErrorBanner(err instanceof Error ? err.message : "The thread action failed.");
      } finally {
        setThreadBusy(false);
      }
    },
    [client, loadThreadDetail],
  );

  const handleMessageThread = useCallback(
    async (threadId: string, text: string) => {
      if (!client.messageThread) {
        return;
      }
      setThreadBusy(true);
      setErrorBanner("");
      try {
        const next = await client.messageThread(threadId, text);
        setThreadsState(next);
        const outcome = next.thread?.outcome;
        if (outcome === "new_thread" && next.thread) {
          setSelectedThreadId(next.thread.id);
          setStatusMessage("That thread had ended, so a follow-up thread started");
          await loadThreadDetail(next.thread.id);
        } else {
          setStatusMessage(outcome === "queued" ? "Message queued for the thread" : "Message sent");
          await loadThreadDetail(threadId);
        }
      } catch (err) {
        setErrorBanner(err instanceof Error ? err.message : "Failed to message the thread.");
      } finally {
        setThreadBusy(false);
      }
    },
    [client, loadThreadDetail],
  );

  const handleSaveThreadSettings = useCallback(
    async (verifyCommand: string | null) => {
      if (!client.updateThreadSettings) {
        return;
      }
      try {
        setThreadsState(await client.updateThreadSettings({ verifyCommand }));
        setStatusMessage(verifyCommand ? `Threads are checked with ${verifyCommand}` : "Thread check reset");
      } catch (err) {
        setErrorBanner(err instanceof Error ? err.message : "Failed to save thread settings.");
      }
    },
    [client],
  );

  const workerProvider =
    acpSession.configOptions.find((opt) => opt.id === "provider")?.currentValue ?? "";

  const handleReviewSuperTicketDiff = useCallback(
    async (thread: { id: string; title: string }) => {
      if (!client.getSuperTicketDiff) {
        return;
      }
      const ticket = { ticket_id: thread.id, title: thread.title };
      setThreadBusy(true);
      setErrorBanner("");
      try {
        const diffResp = await client.getSuperTicketDiff(ticket.ticket_id);
        const mapped: PendingDiffItem[] = diffResp.files.map((file) => ({
          id: `super:${ticket.ticket_id}:${file.path}`,
          toolCallId: ticket.ticket_id,
          title: ticket.title,
          path: file.path,
          oldText: file.oldText,
          newText: file.newText,
          applied: false,
        }));
        if (mapped.length > 0) {
          setSuperDiffs((prev) => {
            const existingIds = new Set(mapped.map((m) => m.id));
            return [...prev.filter((item) => !existingIds.has(item.id)), ...mapped];
          });
          setActiveDiffId(mapped[0].id);
          setReviewingDiff(true);
        } else {
          setStatusMessage(`No branch diff files found for ${ticket.ticket_id}`);
        }
      } catch (err) {
        setErrorBanner(
          err instanceof Error ? err.message : `Failed to load diff for ${ticket.ticket_id}`,
        );
      } finally {
        setThreadBusy(false);
      }
    },
    [client],
  );

  const startAgentSession = useCallback(
    async (root: string) => {
      try {
        await acpSession.startSessionFlow(root);
      } catch (acpErr) {
        acpSession.setAgentError(
          acpErr instanceof Error ? acpErr.message : "Failed to connect ACP session.",
        );
      }
    },
    [acpSession],
  );

  const finishConnect = useCallback(
    async (authenticate: () => Promise<boolean>) => {
      setConnecting(true);
      setErrorBanner("");
      try {
        if (!(await authenticate())) {
          setStatusMessage("Disconnected");
          return;
        }
        const root = client.getWorkspaceRoot?.() ?? "";
        setWorkspaceRoot(root);
        void loadProviderKeys();
        if (!root && client.openWorkspace) {
          // Studio started without a folder: ask for one before loading anything.
          setConnected(true);
          setWorkspacePickerOpen(true);
          setStatusMessage("Connected. Open a folder to start.");
          return;
        }
        await loadWorkspace();
        setConnected(true);
        setAgentPanelOpen(true);
    setChatMode("agent");
        setStatusMessage("Connected");
        void loadMemory();
        void loadThreads();
        await startAgentSession(root);
      } catch (err) {
        setErrorBanner(err instanceof Error ? err.message : "Failed to connect.");
        setStatusMessage("Connection failed");
      } finally {
        setConnecting(false);
      }
    },
    [client, loadMemory, loadProviderKeys, loadThreads, loadWorkspace, startAgentSession],
  );

  const handleConnect = useCallback(
    (bearerToken: string) =>
      finishConnect(async () => {
        await client.connectWithToken(bearerToken);
        return true;
      }),
    [client, finishConnect],
  );

  // Connect on load without typing the token: `agent-forge studio` opens a link whose
  // fragment carries it (never sent to a server), and a reload reuses the session cookie.
  const autoConnectTried = useRef(false);
  useEffect(() => {
    if (autoConnectTried.current) {
      return;
    }
    autoConnectTried.current = true;
    const fragmentToken = takeFragmentToken();
    if (fragmentToken) {
      void handleConnect(fragmentToken);
      return;
    }
    if (client.resumeSession) {
      const resume = client.resumeSession.bind(client);
      void finishConnect(() => resume().catch(() => false));
    }
  }, [client, finishConnect, handleConnect]);

  // Live file sync: follow disk changes while a folder is open, batching bursts.
  useEffect(() => {
    if (!connected || !workspaceRoot || !client.watchWorkspace) {
      return;
    }
    let pending = new Set<string>();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const flush = (): void => {
      const paths = pending;
      pending = new Set<string>();
      timer = undefined;
      void Promise.all([
        client.listTree("", 6).then(setEntries),
        client.getGitStatus().then((status) => {
          setBranch(status.branch);
          setGitEntries(status.entries);
        }),
        syncTabsFromDisk(paths),
      ]).catch(() => {
        // A failed refresh is retried on the next change event.
      });
    };
    const stop = client.watchWorkspace((change) => {
      for (const path of [...change.added, ...change.modified, ...change.deleted]) {
        pending.add(path);
      }
      if (timer === undefined) {
        timer = setTimeout(flush, 150);
      }
    });
    return () => {
      stop();
      if (timer !== undefined) {
        clearTimeout(timer);
      }
    };
  }, [client, connected, syncTabsFromDisk, workspaceRoot]);

  // Servers the agent started in its sandbox, shown as chips in the status bar.
  const [previewPorts, setPreviewPorts] = useState<PreviewPort[]>([]);
  const [processes, setProcesses] = useState<BackgroundProcess[]>([]);
  const [processesOpen, setProcessesOpen] = useState(false);
  const [activityTick, setActivityTick] = useState(0);
  const previewOpenRef = useRef(false);
  previewOpenRef.current = previewOpen;
  const previewRef = useRef(preview);
  previewRef.current = preview;

  const handleOpenPreview = useCallback(
    async (target: PreviewPort, reason?: string) => {
      if (!client.forwardPreviewPort) {
        return;
      }
      try {
        // The bridge reuses a live listener, and replaces one whose sandbox restarted.
        const url = await client.forwardPreviewPort(target.port, target.sessionId);
        setPreviewPorts((prev) =>
          prev.map((p) =>
            p.port === target.port && p.sessionId === target.sessionId ? { ...p, url } : p,
          ),
        );
        setPreview({ sessionId: target.sessionId, port: target.port, url });
        setPreviewOpen(true);
        setReviewingDiff(false);
        setStatusMessage(reason ?? `Previewing port ${target.port}`);
      } catch (error) {
        const detail = error instanceof Error ? error.message : String(error);
        setStatusMessage(`Could not open port ${target.port}: ${detail}`);
      }
    },
    [client],
  );
  const openPreviewRef = useRef(handleOpenPreview);
  openPreviewRef.current = handleOpenPreview;

  const handleStopPort = useCallback(
    async (target: PreviewPort) => {
      if (!client.stopPreviewPort) {
        return;
      }
      try {
        await client.stopPreviewPort(target.port, target.sessionId);
        setStatusMessage(`Stopped the server on port ${target.port}`);
      } catch (error) {
        const detail = error instanceof Error ? error.message : String(error);
        setStatusMessage(`Could not stop port ${target.port}: ${detail}`);
      }
      setActivityTick((t) => t + 1);
    },
    [client],
  );

  const handleStopProcess = useCallback(
    async (target: BackgroundProcess) => {
      if (!client.stopProcess) {
        return;
      }
      try {
        await client.stopProcess(target.sessionId, target.processId);
        setStatusMessage(`Stopped ${target.command}`);
      } catch (error) {
        const detail = error instanceof Error ? error.message : String(error);
        setStatusMessage(`Could not stop ${target.command}: ${detail}`);
      }
      setActivityTick((t) => t + 1);
    },
    [client],
  );

  const loadProcessLog = useCallback(
    (target: BackgroundProcess) => {
      if (!client.readProcessLog) {
        return Promise.reject(new Error("This bridge cannot read process logs."));
      }
      return client.readProcessLog(target.sessionId, target.processId);
    },
    [client],
  );

  useEffect(() => {
    const list = client.listSandboxActivity
      ? client.listSandboxActivity.bind(client)
      : client.listPreviewPorts
        ? async () => ({ ports: await client.listPreviewPorts!(), processes: [] })
        : null;
    if (!connected || !workspaceRoot || !list) {
      setPreviewPorts([]);
      setProcesses([]);
      setPreview(null);
      setPreviewOpen(false);
      return;
    }
    let cancelled = false;
    // Ports already running when Studio connects are listed but not opened.
    let seen: Set<string> | null = null;
    const refresh = (): void => {
      if (typeof document !== "undefined" && document.hidden) {
        return;
      }
      void list()
        .then(({ ports, processes: procs }) => {
          if (cancelled) {
            return;
          }
          setPreviewPorts((prev) =>
            JSON.stringify(prev) === JSON.stringify(ports) ? prev : ports,
          );
          setProcesses((prev) => (JSON.stringify(prev) === JSON.stringify(procs) ? prev : procs));
          const keys = new Set(ports.map((p) => `${p.sessionId}:${p.port}`));
          const current = previewRef.current;
          if (current && !keys.has(`${current.sessionId}:${current.port}`)) {
            setPreview(null);
            setPreviewOpen(false);
            setStatusMessage(`The server on port ${current.port} stopped`);
          }
          const fresh = seen ? ports.find((p) => !seen?.has(`${p.sessionId}:${p.port}`)) : undefined;
          seen = keys;
          if (fresh && !previewOpenRef.current) {
            void openPreviewRef.current(
              fresh,
              `The agent started a server on port ${fresh.port}. Showing its preview.`,
            );
          }
        })
        .catch(() => {
          // The next poll retries; a bridge without preview support shows no chips.
        });
    };
    refresh();
    const timer = setInterval(refresh, PREVIEW_POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [client, connected, workspaceRoot, activityTick]);

  const resolveDiskConflict = useCallback((path: string, useDisk: boolean) => {
    setTabs((prev) =>
      prev.map((tab) => {
        if (tab.path !== path || tab.diskContent === undefined) {
          return tab;
        }
        const disk = tab.diskContent;
        return useDisk
          ? { ...tab, content: disk, savedContent: disk, dirty: false, diskContent: undefined }
          : { ...tab, savedContent: disk, dirty: tab.content !== disk, diskContent: undefined };
      }),
    );
  }, []);

  const handleOpenWorkspace = useCallback(
    async (path: string, create: boolean) => {
      if (!client.openWorkspace) {
        return;
      }
      setOpeningWorkspace(true);
      try {
        // Errors propagate to the picker, which shows them next to the path.
        const root = await client.openWorkspace(path, create);
        acpSession.reset();
        setTabs([]);
        setActivePath(null);
        setReviewingDiff(false);
        setActiveDiffId(null);
        setSuperDiffs([]);
        setThreadsState(null);
        setSelectedThreadId(null);
        setThreadDetail(null);
        superSession.reset();
        superStartedFor.current = null;
        setMemoryEntries([]);
        setTerminalOpen(false);
        setWorkspaceRoot(root);
        setWorkspacePickerOpen(false);
        setErrorBanner("");
        await loadWorkspace();
        setAgentPanelOpen(true);
        setChatMode("agent");
        setStatusMessage(`Opened ${root}`);
        void loadMemory();
        void loadThreads();
        await startAgentSession(root);
      } finally {
        setOpeningWorkspace(false);
      }
    },
    [acpSession, client, loadMemory, loadThreads, loadWorkspace, startAgentSession, superSession],
  );

  const browseFolders = useCallback(
    async (path: string) => {
      if (!client.browseFolders) {
        throw new Error("This bridge cannot browse folders.");
      }
      return client.browseFolders(path);
    },
    [client],
  );

  const handleDisconnect = useCallback(async () => {
    acpSession.reset();
    await client.logout();
    setConnected(false);
    setAgentPanelOpen(false);
    setMemoryPanelOpen(false);
    setChatMode("agent");
    setThreadsState(null);
    setSelectedThreadId(null);
    setThreadDetail(null);
    superSession.reset();
    superStartedFor.current = null;
    setSuperDiffs([]);
    setTerminalOpen(false);
    setReviewingDiff(false);
    setActiveDiffId(null);
    setMemoryEntries([]);
    setWorkspaceRoot("");
    setWorkspacePickerOpen(false);
    setProviderKeys([]);
    setApiKeysDialog({ open: false });
    setEntries([]);
    setBranch("");
    setGitEntries([]);
    setTabs([]);
    setActivePath(null);
    setStatusMessage("Disconnected");
  }, [acpSession, client]);

  const handleRefresh = useCallback(async () => {
    setErrorBanner("");
    try {
      await loadWorkspace();
      setStatusMessage("Workspace refreshed");
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to refresh workspace.");
    }
  }, [loadWorkspace]);

  const handleOpenFile = useCallback(
    async (filePath: string, lineNumber: number | null = null) => {
      setErrorBanner("");
      const existing = tabs.find((tab) => tab.path === filePath);
      if (existing) {
        setActivePath(filePath);
        setFocusLine(lineNumber);
        return;
      }
      try {
        const file = await client.readFile(filePath);
        const newTab: OpenTab = {
          path: file.path,
          language: detectLanguage(file.path),
          content: file.content,
          savedContent: file.content,
          dirty: false,
        };
        setTabs((prev) => {
          const filtered = prev.filter((item) => item.path !== file.path);
          return [...filtered, newTab];
        });
        setActivePath(file.path);
        setFocusLine(lineNumber);
        setStatusMessage(`Opened ${file.path}`);
      } catch (err) {
        setErrorBanner(err instanceof Error ? err.message : `Failed to open ${filePath}`);
      }
    },
    [client, tabs],
  );

  const handleOpenAgentLocation = useCallback(
    (rawPath: string, lineNumber: number | null) => {
      const root = client.getWorkspaceRoot?.() ?? "";
      const normalized = normalizeWorkspacePath(rawPath, root);
      if (normalized) {
        setReviewingDiff(false);
        void handleOpenFile(normalized, lineNumber);
      }
    },
    [client, handleOpenFile],
  );

  const handleReviewDiff = useCallback(
    (diffBlock: DiffToolCallContent, entry: ToolCallEntry) => {
      const root = client.getWorkspaceRoot?.() ?? "";
      const normalized = normalizeWorkspacePath(diffBlock.path, root);
      const targetId = `${entry.toolCallId}:${normalized}`;
      setActiveDiffId(targetId);
      setReviewingDiff(true);
    },
    [client],
  );

  const syncTabAfterDiffWrite = useCallback((filePath: string, nextContent: string) => {
    setTabs((prev) =>
      prev.map((tab) =>
        tab.path === filePath ? { ...tab, content: nextContent, savedContent: nextContent, dirty: false } : tab,
      ),
    );
  }, []);

  const handleApplyDiff = useCallback(
    async (diff: PendingDiffItem) => {
      setApplyingDiff(true);
      setErrorBanner("");
      try {
        await client.writeFile(diff.path, diff.newText);
        acpSession.markDiffApplied(diff.id, true);
        syncTabAfterDiffWrite(diff.path, diff.newText);
        await loadWorkspace();
        setStatusMessage(`Applied diff to ${diff.path}`);
      } catch (err) {
        setErrorBanner(err instanceof Error ? err.message : `Failed to apply diff to ${diff.path}`);
      } finally {
        setApplyingDiff(false);
      }
    },
    [acpSession, client, loadWorkspace, syncTabAfterDiffWrite],
  );

  const handleUndoDiff = useCallback(
    async (diff: PendingDiffItem) => {
      setApplyingDiff(true);
      setErrorBanner("");
      try {
        await client.writeFile(diff.path, diff.oldText);
        acpSession.markDiffApplied(diff.id, false);
        syncTabAfterDiffWrite(diff.path, diff.oldText);
        await loadWorkspace();
        setStatusMessage(`Reverted diff on ${diff.path}`);
      } catch (err) {
        setErrorBanner(err instanceof Error ? err.message : `Failed to undo diff on ${diff.path}`);
      } finally {
        setApplyingDiff(false);
      }
    },
    [acpSession, client, loadWorkspace, syncTabAfterDiffWrite],
  );

  const handleChangeActive = useCallback(
    (nextValue: string) => {
      if (!activePath) {
        return;
      }
      setTabs((prev) =>
        prev.map((tab) =>
          tab.path === activePath
            ? {
                ...tab,
                content: nextValue,
                dirty: nextValue !== tab.savedContent,
              }
            : tab,
        ),
      );
    },
    [activePath],
  );

  const handleSaveActive = useCallback(async () => {
    const current = tabs.find((tab) => tab.path === activePath);
    if (!current || !current.dirty) {
      return;
    }
    setSaving(true);
    setErrorBanner("");
    try {
      await client.writeFile(current.path, current.content);
      setTabs((prev) =>
        prev.map((tab) =>
          tab.path === current.path
            ? { ...tab, savedContent: current.content, dirty: false, diskContent: undefined }
            : tab,
        ),
      );
      const gitStatus = await client.getGitStatus();
      setBranch(gitStatus.branch);
      setGitEntries(gitStatus.entries);
      setStatusMessage(`Saved ${current.path}`);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : `Failed to save ${current.path}`);
    } finally {
      setSaving(false);
    }
  }, [activePath, client, tabs]);

  const handleRevertActive = useCallback(() => {
    if (!activePath) {
      return;
    }
    setTabs((prev) =>
      prev.map((tab) =>
        tab.path === activePath
          ? { ...tab, content: tab.savedContent, dirty: false }
          : tab,
      ),
    );
    setStatusMessage(`Reverted ${activePath}`);
  }, [activePath]);

  const handleCloseTab = useCallback(
    (targetPath: string) => {
      setTabs((prev) => {
        const next = prev.filter((tab) => tab.path !== targetPath);
        if (activePath === targetPath) {
          setActivePath(next.length > 0 ? next[next.length - 1].path : null);
        }
        return next;
      });
    },
    [activePath],
  );

  const activeIsMarkdown = useMemo(
    () => tabs.find((tab) => tab.path === activePath)?.language === "markdown",
    [activePath, tabs],
  );


  const activeTab = useMemo(
    () => tabs.find((tab) => tab.path === activePath) ?? null,
    [activePath, tabs],
  );
  const viewMode: MarkdownViewMode = activeIsMarkdown ? markdownView : "edit";
  const dirtyPaths = useMemo(
    () => new Set(tabs.filter((t) => t.dirty).map((t) => t.path)),
    [tabs],
  );
  const gitStatusMap = useMemo(() => {
    const map = new Map<string, GitStatusEntry>();
    for (const item of gitEntries) {
      map.set(item.path, item);
    }
    return map;
  }, [gitEntries]);
  const activeDiagnostics = useMemo(
    () => (activePath ? diagnostics.filter((diag) => diag.path === activePath) : []),
    [activePath, diagnostics],
  );
  const missingKey = useMemo(() => {
    const status = providerKeys.find((p) => p.provider === workerProvider);
    if (!status || status.source !== null) {
      return null;
    }
    return { provider: status.provider, label: providerLabel(status.provider), envVar: status.envVar };
  }, [providerKeys, workerProvider]);
  const openApiKeys = useCallback((provider?: string) => {
    setApiKeysDialog({ open: true, provider });
  }, []);
  const { recheckModel } = acpSession;
  const closeApiKeys = useCallback(() => {
    setApiKeysDialog({ open: false });
    // A key added or replaced in the dialog may fix the model; check it again.
    recheckModel();
  }, [recheckModel]);

  const allDiffs = useMemo(
    () => [...acpSession.diffs, ...superDiffs],
    [acpSession.diffs, superDiffs],
  );

  // With the agent open, the file pane shows only when it has something in it.
  const editorVisible =
    !agentPanelOpen || tabs.length > 0 || reviewingDiff || previewOpen || terminalOpen;

  const toggleMemoryPanel = useCallback(() => {
    setMemoryPanelOpen((prev) => {
      if (!prev) void loadMemory();
      return !prev;
    });
  }, [loadMemory]);
  const superPanelOpen = agentPanelOpen && chatMode === "super";
  const ensureSuperSession = useCallback(() => {
    if (!workspaceRoot || superStartedFor.current === workspaceRoot) {
      return;
    }
    superStartedFor.current = workspaceRoot;
    superSession.startSessionFlow(workspaceRoot).catch((err: unknown) => {
      superStartedFor.current = null;
      superSession.setAgentError(
        err instanceof Error ? err.message : "Failed to start the Super-Agent.",
      );
    });
  }, [superSession, workspaceRoot]);
  const toggleSuperPanel = useCallback(() => {
    if (superPanelOpen) {
      setChatMode("agent");
      return;
    }
    setChatMode("super");
    setAgentPanelOpen(true);
    void loadThreads();
    ensureSuperSession();
  }, [ensureSuperSession, loadThreads, superPanelOpen]);
  const toggleAgentPanel = useCallback(() => {
    if (agentPanelOpen && chatMode === "agent") {
      setAgentPanelOpen(false);
      return;
    }
    setChatMode("agent");
    setAgentPanelOpen(true);
  }, [agentPanelOpen, chatMode]);

  // Keep thread states fresh: fast while a thread or the Super-Agent works, slow otherwise.
  const threadsActive =
    superSession.promptRunning ||
    (threadsState?.threads ?? []).some(
      (t) => t.live || t.status === "running" || t.status === "checking" || t.status === "queued",
    );
  useEffect(() => {
    if (!connected || !workspaceRoot || !client.listThreads) {
      return undefined;
    }
    const timer = window.setInterval(
      () => void loadThreads(),
      threadsActive ? THREADS_POLL_ACTIVE_MS : THREADS_POLL_IDLE_MS,
    );
    return () => window.clearInterval(timer);
  }, [client, connected, loadThreads, threadsActive, workspaceRoot]);

  // The open thread follows its list row: refetch its detail whenever the row changes.
  const selectedRow = threadsState?.threads.find((t) => t.id === selectedThreadId);
  const selectedStamp = selectedRow
    ? `${selectedRow.updated_at}|${selectedRow.steps}|${selectedRow.status}|${selectedRow.current_step}`
    : "";
  useEffect(() => {
    if (selectedThreadId) {
      void loadThreadDetail(selectedThreadId);
    } else {
      setThreadDetail(null);
    }
  }, [loadThreadDetail, selectedThreadId, selectedStamp]);
  const focusPrompt = useCallback(() => {
    setAgentPanelOpen(true);
    setChatMode("agent");
    requestAnimationFrame(() => composerRef.current?.focus());
  }, []);
  const canManageKeys = Boolean(client.listProviderKeys) && providerKeys.length > 0;
  const actions = useStudioActions({
    connected,
    hasFolder: Boolean(workspaceRoot),
    canOpenFolder: Boolean(client.openWorkspace),
    hasActiveTab: Boolean(activePath),
    activeIsMarkdown,
    hasSession: Boolean(acpSession.activeSessionId),
    promptRunning: acpSession.promptRunning,
    hasDiffs: allDiffs.length > 0,
    canManageKeys,
    canListProcesses: Boolean(client.listSandboxActivity),
    openPalette: () => setPaletteOpen(true),
    openShortcuts: () => setShortcutsOpen(true),
    openQuickOpen: () => setQuickOpenVisible(true),
    openFolder: () => setWorkspacePickerOpen(true),
    saveActive: () => void handleSaveActive(),
    closeActiveTab: () => {
      if (activePath) handleCloseTab(activePath);
    },
    toggleMarkdownView: () => setMarkdownView((prev) => (prev === "preview" ? "edit" : "preview")),
    refresh: () => void handleRefresh(),
    disconnect: () => void handleDisconnect(),
    focusPrompt,
    toggleAgent: () => setAgentPanelOpen((prev) => !prev),
    toggleMemory: toggleMemoryPanel,
    toggleSuperAgent: toggleSuperPanel,
    toggleTerminal: () => setTerminalOpen((prev) => !prev),
    toggleVerification: () => {
      setProcessesOpen(false);
      setVerificationOpen((open) => !open);
    },
    toggleProcesses: () => {
      setVerificationOpen(false);
      setProcessesOpen((open) => !open);
    },
    reviewDiffs: () => {
      setPreviewOpen(false);
      setReviewingDiff(true);
    },
    openApiKeys: () => openApiKeys(),
    newConversation: () => void acpSession.createNewSession(),
    stopTurn: acpSession.cancelTurn,
    dryRun: runDryRun,
    recheckModel: acpSession.recheckModel,
  });
  const history = useMemo(
    () => collectHistory(acpSession.timeline, acpSession.sessions, acpSession.activeSessionId),
    [acpSession.timeline, acpSession.sessions, acpSession.activeSessionId],
  );
  const pickHistory = useCallback(
    (item: HistoryItem) => {
      if (item.kind === "file") {
        setReviewingDiff(false);
        void handleOpenFile(item.value);
      } else if (item.kind === "session") {
        setAgentPanelOpen(true);
    setChatMode("agent");
        void acpSession.selectSession(item.value);
      } else {
        // A past prompt or command goes back in the prompt box to edit and send.
        setAgentPanelOpen(true);
    setChatMode("agent");
        requestAnimationFrame(() =>
          composerRef.current?.setDraft(item.kind === "command" ? `Run \`${item.value}\`` : item.value),
        );
      }
    },
    [acpSession, handleOpenFile],
  );

  // One handler for every shortcut in the registry.
  const actionsRef = useRef(actions);
  actionsRef.current = actions;
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent): void {
      const action = actionForEvent(actionsRef.current, event);
      if (action) {
        event.preventDefault();
        action.run();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  return (
    <div className="studio-shell">
      <ConnectBar
        connected={connected}
        connecting={connecting}
        branch={branch}
        workspaceRoot={workspaceRoot}
        onOpenFolder={client.openWorkspace ? () => setWorkspacePickerOpen(true) : undefined}
        onConnect={handleConnect}
        onDisconnect={handleDisconnect}
        onRefresh={handleRefresh}
        onOpenQuickSearch={() => setQuickOpenVisible(true)}
        agentPanelOpen={agentPanelOpen && chatMode === "agent"}
        onToggleAgentPanel={toggleAgentPanel}
        memoryPanelOpen={memoryPanelOpen}
        onToggleMemoryPanel={toggleMemoryPanel}
        onOpenApiKeys={client.listProviderKeys && providerKeys.length > 0 ? () => openApiKeys() : undefined}
        superPanelOpen={superPanelOpen}
        superCounts={threadsState?.counts}
        onToggleSuperPanel={toggleSuperPanel}
        terminalOpen={terminalOpen}
        onToggleTerminal={() => setTerminalOpen((prev) => !prev)}
      />

      {errorBanner ? (
        <div className="error-banner" role="alert">
          <span>{errorBanner}</span>
          <button type="button" className="btn-secondary" onClick={() => setErrorBanner("")}>
            Dismiss
          </button>
        </div>
      ) : null}

      <div className="studio-main" ref={mainRowRef}>
        <FileExplorer
          entries={entries}
          activePath={activePath}
          dirtyPaths={dirtyPaths}
          gitStatusMap={gitStatusMap}
          onSelectFile={(filePath) => {
            setReviewingDiff(false);
            setPreviewOpen(false);
            void handleOpenFile(filePath);
          }}
        />

        {superPanelOpen ? (
          <SuperAgentPanel
            chat={{
              connected,
              connectionState: superSession.connectionState,
              sessions: superSession.sessions,
              activeSessionId: superSession.activeSessionId,
              configOptions: superSession.configOptions,
              availableCommands: [],
              planEntries: superSession.planEntries,
              timeline: superSession.timeline,
              pendingPermission: superSession.pendingPermission,
              pendingPermissionCount: superSession.pendingPermissionCount,
              usage: superSession.usage,
              promptRunning: superSession.promptRunning,
              agentError: superSession.agentError,
              onDismissError: () => superSession.setAgentError(""),
              onSelectSession: (sessionId) => void superSession.selectSession(sessionId),
              onNewSession: () => void superSession.createNewSession(),
              onChangeConfig: (configId, value) =>
                void superSession.changeConfigOption(configId, value),
              onSendPrompt: (text) => void superSession.submitPrompt(text),
              modelHealth: superSession.modelHealth,
              onRecheckModel: superSession.recheckModel,
              onCancelTurn: superSession.cancelTurn,
              onRespondPermission: superSession.respondPermission,
              onOpenLocation: handleOpenAgentLocation,
              draftStore,
              missingKey,
              onAddKey: openApiKeys,
            }}
            threads={threadsState?.threads ?? []}
            counts={threadsState?.counts ?? {}}
            settings={threadsState?.settings ?? null}
            selectedThreadId={selectedThreadId}
            threadDetail={threadDetail}
            busy={threadBusy}
            modelLabel={[
              superSession.configOptions.find((opt) => opt.id === "provider")?.currentValue,
              superSession.configOptions.find((opt) => opt.id === "model")?.currentValue,
            ]
              .filter(Boolean)
              .join(" / ")}
            onSelectThread={setSelectedThreadId}
            onMessageThread={handleMessageThread}
            onApproveThread={(id) =>
              void runThreadAction(id, client.approveThread, "The thread is running")
            }
            onCancelThread={(id) => void runThreadAction(id, client.cancelThread, "Thread stopped")}
            onIntegrateThread={(id) =>
              void runThreadAction(id, client.integrateThread, "Thread integrated").then(() =>
                loadWorkspace(),
              )
            }
            onReviewThreadDiff={(thread) => void handleReviewSuperTicketDiff(thread)}
            onSaveSettings={client.updateThreadSettings ? handleSaveThreadSettings : undefined}
            onClose={() => setChatMode("agent")}
          />
        ) : agentPanelOpen ? (
          <AgentPanel
            connected={connected}
            connectionState={acpSession.connectionState}
            sessions={acpSession.sessions}
            activeSessionId={acpSession.activeSessionId}
            configOptions={acpSession.configOptions}
            availableCommands={acpSession.availableCommands}
            planEntries={acpSession.planEntries}
            timeline={acpSession.timeline}
            pendingPermission={acpSession.pendingPermission}
            pendingPermissionCount={acpSession.pendingPermissionCount}
            usage={acpSession.usage}
            promptRunning={acpSession.promptRunning}
            agentError={acpSession.agentError}
            onDismissError={() => acpSession.setAgentError("")}
            onSelectSession={(sessionId) => void acpSession.selectSession(sessionId)}
            onNewSession={() => void acpSession.createNewSession()}
            onChangeConfig={(configId, value) =>
              void acpSession.changeConfigOption(configId, value)
            }
            imageInputSupported={acpSession.imageInputSupported}
            onSendPrompt={(text, images) => void acpSession.submitPrompt(text, images)}
            modelHealth={acpSession.modelHealth}
            onRecheckModel={acpSession.recheckModel}
            onDryRun={acpSession.promptRunning ? undefined : runDryRun}
            onCancelTurn={acpSession.cancelTurn}
            onRespondPermission={acpSession.respondPermission}
            onOpenLocation={handleOpenAgentLocation}
            onReviewDiff={handleReviewDiff}
            files={entries}
            draftStore={draftStore}
            composerRef={composerRef}
            missingKey={missingKey}
            onAddKey={openApiKeys}
          />
        ) : null}

        {agentPanelOpen && editorVisible ? (
          <ResizeHandle
            label="Resize file pane"
            value={editorWidth}
            min={EDITOR_WIDTH_MIN}
            max={EDITOR_WIDTH_MAX}
            defaultValue={EDITOR_WIDTH_DEFAULT}
            containerRef={mainRowRef}
            onChange={setEditorWidth}
          />
        ) : null}

        <main
          className={`studio-editor-column${agentPanelOpen ? " is-secondary" : ""}`}
          hidden={!editorVisible}
          style={agentPanelOpen ? { flexBasis: `${editorWidth}%` } : undefined}
        >
          <TabBar
            tabs={tabs}
            activePath={activePath}
            saving={saving}
            onSelectTab={(filePath) => {
              setReviewingDiff(false);
              setPreviewOpen(false);
              setActivePath(filePath);
              setFocusLine(null);
            }}
            onCloseTab={handleCloseTab}
            onSaveActive={() => void handleSaveActive()}
            onRevertActive={handleRevertActive}
            markdownView={activeIsMarkdown ? markdownView : undefined}
            onMarkdownViewChange={setMarkdownView}
          />
          {reviewingDiff && allDiffs.length > 0 ? (
            <DiffReviewPane
              diffs={allDiffs}
              activeDiffId={activeDiffId}
              applying={applyingDiff}
              onSelectDiff={(id) => setActiveDiffId(id)}
              onApplyDiff={handleApplyDiff}
              onUndoDiff={handleUndoDiff}
              onClose={() => setReviewingDiff(false)}
              diffRenderer={diffRenderer}
            />
          ) : previewOpen && preview ? (
            <PreviewPane
              target={preview}
              ports={previewPorts}
              onSelectPort={(p) => void handleOpenPreview(p)}
              onClose={() => setPreviewOpen(false)}
            />
          ) : (
            <>
            {activeTab?.diskContent !== undefined ? (
              <div className="disk-conflict-bar" role="alert">
                <span>
                  {activeTab.path} changed on disk while you have unsaved edits.
                </span>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => resolveDiskConflict(activeTab.path, true)}
                >
                  Load disk version
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => resolveDiskConflict(activeTab.path, false)}
                >
                  Keep my edits
                </button>
              </div>
            ) : null}
            <div className={`editor-split is-${viewMode}`}>
              {!activeTab ? (
                <WelcomeScreen
                  connected={connected}
                  connecting={connecting}
                  workspaceRoot={workspaceRoot}
                  modelHealth={acpSession.modelHealth}
                  onOpenFolder={client.openWorkspace ? () => setWorkspacePickerOpen(true) : undefined}
                  onDryRun={acpSession.activeSessionId && !acpSession.promptRunning ? runDryRun : undefined}
                  onFocusPrompt={focusPrompt}
                />
              ) : viewMode !== "preview" ? (
                <CodeEditorPane
                  path={activeTab?.path ?? null}
                  value={activeTab?.content ?? ""}
                  language={activeTab?.language ?? "plaintext"}
                  diagnostics={activeDiagnostics}
                  focusLine={focusLine}
                  onChange={handleChangeActive}
                  onSave={() => void handleSaveActive()}
                  editorRenderer={editorRenderer}
                  onScrollRatio={viewMode === "split" ? setEditorScrollRatio : undefined}
                />
              ) : null}
              {activeTab && viewMode !== "edit" ? (
                <MarkdownPreview
                  path={activeTab.path}
                  source={activeTab.content}
                  imageUrl={client.imageUrl?.bind(client)}
                  onOpenFile={(target) => void handleOpenFile(target)}
                  scrollRatio={viewMode === "split" ? editorScrollRatio : null}
                />
              ) : null}
            </div>
            </>
          )}
          <TerminalPanel
            open={terminalOpen}
            connected={connected}
            webSocketFactory={terminalWsFactory}
            onClose={() => setTerminalOpen(false)}
          />
        </main>

        <MemoryPanel
          open={memoryPanelOpen}
          connected={connected}
          memoryPath={memoryPath}
          entries={memoryEntries}
          loading={memoryLoading}
          onAdd={handleAddMemory}
          onRemove={handleRemoveMemory}
          onClear={handleClearMemory}
          onRefresh={loadMemory}
          onOpenRawFile={(filePath) => {
            setReviewingDiff(false);
            void handleOpenFile(filePath);
          }}
          onClose={() => setMemoryPanelOpen(false)}
        />



      </div>

      {verificationOpen ? (
        <VerificationPanel
          run={verificationRun}
          onClose={() => setVerificationOpen(false)}
          onOpenLocation={handleOpenAgentLocation}
          onRerun={
            client.rerunCommand && acpSession.activeSessionId
              ? (command) => client.rerunCommand!(acpSession.activeSessionId!, command)
              : undefined
          }
          onAskFix={(prompt) => {
            setVerificationOpen(false);
            composerRef.current?.setDraft(prompt);
          }}
        />
      ) : null}

      {processesOpen ? (
        <ProcessesTray
          ports={previewPorts}
          processes={processes}
          onClose={() => setProcessesOpen(false)}
          onPreview={(p) => {
            setProcessesOpen(false);
            void handleOpenPreview(p);
          }}
          onStopPort={handleStopPort}
          onStopProcess={handleStopProcess}
          loadLog={loadProcessLog}
        />
      ) : null}

      <DiagnosticsBar
        activePath={activeTab?.path ?? null}
        language={activeTab?.language ?? "plaintext"}
        dirty={activeTab?.dirty ?? false}
        diagnostics={diagnostics}
        statusMessage={statusMessage}
        verification={acpSession.verification}
        verificationOpen={verificationOpen}
        onOpenVerification={() => {
          setProcessesOpen(false);
          setVerificationOpen((open) => !open);
        }}
        terminalOpen={terminalOpen}
        onToggleTerminal={() => setTerminalOpen((prev) => !prev)}
        previewPorts={previewPorts}
        onOpenPreview={client.forwardPreviewPort ? (p) => void handleOpenPreview(p) : undefined}
        runningProcesses={processes.filter((p) => p.running).length}
        processesOpen={processesOpen}
        onToggleProcesses={
          client.listSandboxActivity && (processes.length > 0 || previewPorts.length > 0 || processesOpen)
            ? () => setProcessesOpen((open) => !open)
            : undefined
        }
        onSelectDiagnostic={(diag) => {
          setReviewingDiff(false);
          void handleOpenFile(diag.path, diag.line);
        }}
      />

      <WorkspacePicker
        open={connected && workspacePickerOpen}
        initialPath={client.getSuggestedWorkspace?.() || workspaceRoot}
        currentRoot={workspaceRoot}
        busy={openingWorkspace}
        browse={browseFolders}
        onOpenFolder={handleOpenWorkspace}
        onCancel={workspaceRoot ? () => setWorkspacePickerOpen(false) : undefined}
      />

      <ApiKeysDialog
        open={connected && apiKeysDialog.open}
        providers={providerKeys}
        storePath={keyStorePath}
        focusProvider={apiKeysDialog.provider}
        onSave={handleSaveProviderKey}
        onTest={handleTestProviderKey}
        onRemove={handleRemoveProviderKey}
        onClose={closeApiKeys}
      />

      <CommandPalette
        open={paletteOpen}
        actions={actions}
        history={history}
        onClose={() => setPaletteOpen(false)}
        onPickHistory={pickHistory}
      />
      <ShortcutsView open={shortcutsOpen} actions={actions} onClose={() => setShortcutsOpen(false)} />

      <QuickOpenModal
        open={quickOpenVisible}
        entries={entries}
        onClose={() => setQuickOpenVisible(false)}
        onSelectFile={(filePath) => void handleOpenFile(filePath)}
      />
    </div>
  );
}

export default StudioApp;
