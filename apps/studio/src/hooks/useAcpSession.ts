import { useCallback, useEffect, useRef, useState } from "react";
import type { ToolCallEntry } from "../components/ToolCallCard";
import type {
  ACPConnectionState,
  ACPReadFileHandler,
  ACPTransport,
  AvailableCommand,
  ModelHealth,
  NetworkStatus,
  PermissionRequest,
  PlanEntry,
  PromptContext,
  PromptImageInput,
  PromptOptions,
  SessionConfigOption,
  SessionInfo,
  SessionRole,
  SessionUpdate,
  AgentErrorInfo,
  TurnReceipt,
  UsageReport,
  RewindResult,
  RewindScope,
  ForkResult,
} from "../types/acp";
import { AcpRequestError } from "../services/acpClient";
import { genericAgentError, parseAgentError } from "../utils/agentError";
import { contextBlocks } from "../utils/mentions";
import { parseNetwork } from "../utils/network";
import { parseReceipt } from "../utils/receipt";
import type { PendingDiffItem, VerificationSummary } from "../types/workspace";

/** How a turn sent with `submitPrompt` ended; `null` when it could not run. */
export interface TurnOutcome {
  stopReason: string;
  receipt: TurnReceipt | null;
  /** The run failed with an error card. */
  failed: boolean;
}

export type TimelineEntry =
  | { kind: "user"; id: string; text: string; images?: PromptImageInput[]; context?: PromptContext[] }
  | { kind: "assistant"; id: string; text: string }
  | { kind: "thought"; id: string; text: string }
  | { kind: "receipt"; id: string; receipt: TurnReceipt }
  /** A run-ending error; ``prompt`` is what to resend for "Try again". */
  | { kind: "error"; id: string; error: AgentErrorInfo; prompt: string }
  | ToolCallEntry;

interface UseAcpSessionOptions {
  acp: ACPTransport;
  onTurnCompleted?: () => Promise<void> | void;
  readFileBuffer?: ACPReadFileHandler;
  /**
   * "supervisor" drives the Super-Agent chat: it resumes the folder's latest
   * Super-Agent conversation and lists only those. Default "agent".
   */
  role?: SessionRole;
}

function sessionRole(info: SessionInfo): SessionRole {
  return info._meta?.role === "supervisor" ? "supervisor" : "agent";
}

function normalizeDiffPath(rawPath: string, workspaceRoot: string): string {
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

/** Waits before each reconnect attempt; the last one repeats. */
const RECONNECT_DELAYS_MS = [1000, 2000, 5000, 10000, 30000];

export function useAcpSession({
  acp,
  onTurnCompleted,
  readFileBuffer,
  role = "agent",
}: UseAcpSessionOptions) {
  const ofRole = useCallback(
    (list: SessionInfo[]) => list.filter((info) => sessionRole(info) === role),
    [role],
  );
  const openSession = useCallback(
    (cwd: string) =>
      role === "supervisor" ? acp.newSession(cwd, { role }) : acp.newSession(cwd),
    [acp, role],
  );
  const [connectionState, setConnectionState] = useState<ACPConnectionState>(
    acp.getConnectionState(),
  );
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [configOptions, setConfigOptions] = useState<SessionConfigOption[]>([]);
  const [availableCommands, setAvailableCommands] = useState<AvailableCommand[]>([]);
  const [planEntries, setPlanEntries] = useState<PlanEntry[]>([]);
  const [timeline, setTimeline] = useState<TimelineEntry[]>([]);
  const [diffs, setDiffs] = useState<PendingDiffItem[]>([]);
  const [verification, setVerification] = useState<VerificationSummary>({
    status: "idle",
    detail: "No verification run yet",
  });
  const [permissionQueue, setPermissionQueue] = useState<PermissionRequest[]>([]);
  const [usage, setUsage] = useState<UsageReport | null>(null);
  const [network, setNetwork] = useState<NetworkStatus | null>(null);
  const [promptRunning, setPromptRunning] = useState(false);
  const [agentError, setAgentError] = useState("");
  const [imageInputSupported, setImageInputSupported] = useState(false);
  const [modelHealth, setModelHealth] = useState<ModelHealth>({ status: "unknown" });
  const [healthNonce, setHealthNonce] = useState(0);

  const activeSessionRef = useRef<string | null>(null);
  /** The chat was started and not reset, so a dropped connection comes back on its own. */
  const wantConnectedRef = useRef(false);
  const reconnectAttemptRef = useRef(0);
  const entryCounterRef = useRef(0);
  const workspaceRootRef = useRef("");
  const turnFailedExecuteRef = useRef(false);
  const toolTitlesRef = useRef<Map<string, { title: string; kind: string }>>(new Map());

  useEffect(() => {
    activeSessionRef.current = activeSessionId;
  }, [activeSessionId]);

  useEffect(() => {
    // A chat without editor buffers (the Super-Agent) leaves the handler alone.
    if (!readFileBuffer) return undefined;
    acp.setReadFileHandler(readFileBuffer);
    return () => acp.setReadFileHandler(null);
  }, [acp, readFileBuffer]);

  const nextId = useCallback((prefix: string): string => {
    entryCounterRef.current += 1;
    return `${prefix}-${entryCounterRef.current}`;
  }, []);

  const applySessionUpdate = useCallback(
    (sessionId: string, update: SessionUpdate) => {
      if (activeSessionRef.current && sessionId !== activeSessionRef.current) {
        return;
      }
      switch (update.sessionUpdate) {
        case "user_message_chunk": {
          const text = update.content.text;
          setTimeline((prev) => {
            const last = prev[prev.length - 1];
            if (last && last.kind === "user") {
              return [...prev.slice(0, -1), { ...last, text: last.text + text }];
            }
            return [...prev, { kind: "user", id: nextId("usr"), text }];
          });
          break;
        }
        case "agent_message_chunk": {
          const text = update.content.text;
          setTimeline((prev) => {
            const last = prev[prev.length - 1];
            if (last && last.kind === "assistant") {
              return [...prev.slice(0, -1), { ...last, text: last.text + text }];
            }
            return [...prev, { kind: "assistant", id: nextId("ast"), text }];
          });
          break;
        }
        case "agent_thought_chunk": {
          const text = update.content.text;
          setTimeline((prev) => {
            const last = prev[prev.length - 1];
            if (last && last.kind === "thought") {
              return [...prev.slice(0, -1), { ...last, text: last.text + text }];
            }
            return [...prev, { kind: "thought", id: nextId("tht"), text }];
          });
          break;
        }
        case "tool_call": {
          toolTitlesRef.current.set(update.toolCallId, {
            title: update.title,
            kind: update.kind,
          });
          setTimeline((prev) => {
            const existingIdx = prev.findIndex(
              (item) => item.kind === "tool" && item.toolCallId === update.toolCallId,
            );
            const existing = existingIdx >= 0 ? prev[existingIdx] : null;
            const nextEntry: ToolCallEntry = {
              kind: "tool",
              id: existing ? existing.id : nextId("tool"),
              toolCallId: update.toolCallId,
              title: update.title,
              toolKind: update.kind,
              status: update.status,
              rawInput: update.rawInput,
              content: [],
              locations: update.locations ?? [],
              startedAt: (existing?.kind === "tool" ? existing.startedAt : undefined) ?? Date.now(),
            };
            if (existingIdx >= 0) {
              const copy = [...prev];
              copy[existingIdx] = nextEntry;
              return copy;
            }
            return [...prev, nextEntry];
          });
          break;
        }
        case "tool_call_update": {
          if (update._meta?.agentForge?.outputDelta) {
            const delta = (update.content ?? [])
              .map((block) => (block.type === "content" ? block.content.text : ""))
              .join("");
            setTimeline((prev) =>
              prev.map((item) =>
                item.kind === "tool" && item.toolCallId === update.toolCallId
                  ? { ...item, liveOutput: (item.liveOutput ?? "") + delta }
                  : item,
              ),
            );
            break;
          }
          const meta = toolTitlesRef.current.get(update.toolCallId);
          if (meta?.kind === "execute" && update.status === "failed") {
            turnFailedExecuteRef.current = true;
            setVerification({
              status: "failed",
              detail: `${meta.title} failed`,
            });
          }
          const incomingDiffs = (update.content ?? []).filter(
            (block): block is Extract<typeof block, { type: "diff" }> => block.type === "diff",
          );
          if (incomingDiffs.length > 0) {
            setDiffs((prev) => {
              const next = [...prev];
              for (const diffBlock of incomingDiffs) {
                const normPath = normalizeDiffPath(diffBlock.path, workspaceRootRef.current);
                const diffId = `${update.toolCallId}:${normPath}`;
                const existingIdx = next.findIndex((item) => item.id === diffId);
                const record: PendingDiffItem = {
                  id: diffId,
                  toolCallId: update.toolCallId,
                  title: meta?.title ?? "Edit",
                  path: normPath,
                  oldText: diffBlock.oldText ?? "",
                  newText: diffBlock.newText,
                  applied: false,
                };
                if (existingIdx >= 0) {
                  next[existingIdx] = record;
                } else {
                  next.push(record);
                }
              }
              return next;
            });
          }
          setTimeline((prev) =>
            prev.map((item) => {
              if (item.kind !== "tool" || item.toolCallId !== update.toolCallId) {
                return item;
              }
              return {
                ...item,
                status: update.status ?? item.status,
                content:
                  update.content && update.content.length > 0 ? update.content : item.content,
                locations:
                  update.locations && update.locations.length > 0
                    ? update.locations
                    : item.locations,
                rawOutput: update.rawOutput !== undefined ? update.rawOutput : item.rawOutput,
              };
            }),
          );
          break;
        }
        case "plan": {
          setPlanEntries(update.entries);
          break;
        }
        case "available_commands_update": {
          setAvailableCommands(update.availableCommands);
          break;
        }
        case "config_option_update": {
          setConfigOptions(update.configOptions);
          break;
        }
        case "current_mode_update": {
          setConfigOptions((prev) =>
            prev.map((opt) =>
              opt.id === "mode" ? { ...opt, currentValue: update.currentModeId } : opt,
            ),
          );
          break;
        }
      }
    },
    [nextId],
  );

  useEffect(() => {
    const unsubUpdate = acp.onSessionUpdate(applySessionUpdate);
    const unsubPerm = acp.onPermissionRequest((req) => {
      setPermissionQueue((prev) => [...prev, req]);
    });
    const unsubUsage =
      acp.onUsage?.((report) => {
        if (report.sessionId === activeSessionRef.current) {
          setUsage(report);
        }
      }) ?? (() => {});
    const unsubConn = acp.onConnectionChange((state, detail) => {
      setConnectionState(state);
      if (state === "error" && detail) {
        setAgentError(detail);
      }
    });
    return () => {
      unsubUpdate();
      unsubPerm();
      unsubUsage();
      unsubConn();
    };
  }, [acp, applySessionUpdate]);

  // Check the model whenever the session, model or provider changes, so a bad
  // key shows up before the first prompt rather than after it.
  const currentModel = configOptions.find((opt) => opt.id === "model")?.currentValue ?? "";
  const currentProvider = configOptions.find((opt) => opt.id === "provider")?.currentValue ?? "";
  const acpRef = useRef(acp);
  acpRef.current = acp;
  useEffect(() => {
    const sessionId = activeSessionId;
    const transport = acpRef.current;
    if (!sessionId || !currentModel || !transport.checkModel) {
      setModelHealth((prev) => (prev.status === "unknown" ? prev : { status: "unknown" }));
      return;
    }
    let stale = false;
    setModelHealth({ status: "checking", model: currentModel });
    transport
      .checkModel(sessionId)
      .then((res) => {
        if (stale) return;
        if (res.status === "ok") {
          setModelHealth({ status: "ok", model: res.model || currentModel });
        } else {
          const card = parseAgentError({ agentForge: { error: res.error } });
          setModelHealth({
            status: "error",
            model: res.model || currentModel,
            error: card ?? genericAgentError("The model did not answer."),
          });
        }
      })
      .catch(() => {
        // An agent without the extension: say nothing rather than guess.
        if (!stale) setModelHealth({ status: "unknown" });
      });
    return () => {
      stale = true;
    };
  }, [activeSessionId, currentModel, currentProvider, healthNonce]);

  const recheckModel = useCallback(() => setHealthNonce((n) => n + 1), []);

  /** Close the sandbox network for the active session. */
  const turnNetworkOff = useCallback(async () => {
    const sessionId = activeSessionRef.current;
    if (!sessionId || !acp.network) {
      return;
    }
    try {
      const status = await acp.network(sessionId, "off");
      if (activeSessionRef.current === sessionId) {
        setNetwork(status.mode === "off" ? null : status);
      }
    } catch (err) {
      setAgentError(err instanceof Error ? err.message : "Could not turn the network off.");
    }
  }, [acp]);

  const startSessionFlow = useCallback(
    async (workspaceRoot: string) => {
      workspaceRootRef.current = workspaceRoot;
      setAgentError("");
      await acp.connect();
      wantConnectedRef.current = true;
      reconnectAttemptRef.current = 0;
      const init = await acp.initialize();
      const promptCaps = init?.agentCapabilities?.promptCapabilities as
        | { image?: unknown }
        | undefined;
      setImageInputSupported(promptCaps?.image === true);

      const listResp = await acp.listSessions(workspaceRoot || undefined);
      setSessions(ofRole(listResp.sessions));

      const resume = role === "supervisor" ? ofRole(listResp.sessions)[0] : undefined;
      if (workspaceRoot && resume) {
        activeSessionRef.current = resume.sessionId;
        setActiveSessionId(resume.sessionId);
        const loaded = await acp.loadSession(resume.sessionId, workspaceRoot);
        setConfigOptions(loaded.configOptions);
      } else if (workspaceRoot) {
        const created = await openSession(workspaceRoot);
        activeSessionRef.current = created.sessionId;
        setActiveSessionId(created.sessionId);
        setConfigOptions(created.configOptions);
        const refreshed = await acp.listSessions(workspaceRoot);
        setSessions(ofRole(refreshed.sessions));
      }
    },
    [acp, ofRole, openSession, role],
  );

  const selectSession = useCallback(
    async (sessionId: string) => {
      if (!sessionId) {
        return;
      }
      setAgentError("");
      setTimeline([]);
      setDiffs([]);
      setPlanEntries([]);
      setPermissionQueue([]);
      setUsage(null);
      setNetwork(null);
      toolTitlesRef.current.clear();
      setVerification({ status: "idle", detail: "Session loaded" });
      activeSessionRef.current = sessionId;
      setActiveSessionId(sessionId);
      try {
        const result = await acp.loadSession(sessionId, workspaceRootRef.current || undefined);
        setConfigOptions(result.configOptions);
      } catch (err) {
        setAgentError(err instanceof Error ? err.message : "Failed to load ACP session.");
      }
    },
    [acp],
  );

  const createNewSession = useCallback(async () => {
    const cwd = workspaceRootRef.current;
    if (!cwd) {
      setAgentError("Workspace root is unavailable; reconnect bridge first.");
      return;
    }
    setAgentError("");
    setTimeline([]);
    setDiffs([]);
    setPlanEntries([]);
    setPermissionQueue([]);
    setUsage(null);
    setNetwork(null);
    toolTitlesRef.current.clear();
    setVerification({ status: "idle", detail: "New session ready" });
    try {
      const created = await openSession(cwd);
      activeSessionRef.current = created.sessionId;
      setActiveSessionId(created.sessionId);
      setConfigOptions(created.configOptions);
      const listResp = await acp.listSessions(cwd);
      setSessions(ofRole(listResp.sessions));
    } catch (err) {
      setAgentError(err instanceof Error ? err.message : "Failed to create ACP session.");
    }
  }, [acp, ofRole, openSession]);

  const submitPrompt = useCallback(
    async (
      text: string,
      images: PromptImageInput[] = [],
      options: PromptOptions = {},
      context: PromptContext[] = [],
    ): Promise<TurnOutcome | null> => {
      const trimmed = text.trim();
      const sessionId = activeSessionRef.current;
      if ((!trimmed && images.length === 0 && context.length === 0) || !sessionId) {
        return null;
      }
      if (context.length > 0) {
        options = { ...options, context: contextBlocks(context, workspaceRootRef.current ?? "") };
      }
      const sentImages = images.map(({ mimeType, data }) => ({ mimeType, data }));
      setAgentError("");
      turnFailedExecuteRef.current = false;
      setVerification({ status: "running", detail: "Running agent turn" });
      setTimeline((prev) => [
        ...prev,
        {
          kind: "user",
          id: nextId("usr"),
          text: trimmed,
          ...(sentImages.length > 0 ? { images: sentImages } : {}),
          ...(context.length > 0 ? { context } : {}),
        },
      ]);
      setPromptRunning(true);
      try {
        const res =
          options.dryRun || options.context
          ? await acp.sendPrompt(sessionId, trimmed, sentImages, options)
          : sentImages.length
            ? await acp.sendPrompt(sessionId, trimmed, sentImages)
            : await acp.sendPrompt(sessionId, trimmed);
        const receipt = parseReceipt(res._meta);
        const runError = parseAgentError(res._meta);
        if (activeSessionRef.current === sessionId) {
          setNetwork((prev) => {
            const next = parseNetwork(res._meta);
            // Keep the note on how the network opened while it stays open in the same mode.
            if (next && !next.grantedBy && prev?.grantedBy && prev.mode === next.mode) {
              next.grantedBy = prev.grantedBy;
            }
            return next;
          });
        }
        if (activeSessionRef.current === sessionId && (receipt || runError)) {
          setTimeline((prev) => [
            ...prev,
            ...(receipt ? [{ kind: "receipt" as const, id: nextId("rcpt"), receipt }] : []),
            ...(runError ? [{ kind: "error" as const, id: nextId("err"), error: runError, prompt: trimmed }] : []),
          ]);
        }
        if (runError) {
          turnFailedExecuteRef.current = true;
          setVerification({ status: "failed", detail: runError.title });
        }
        if (!turnFailedExecuteRef.current) {
          if (res.stopReason === "end_turn") {
            setVerification({ status: "passed", detail: "Turn completed cleanly" });
          } else {
            setVerification({
              status: "failed",
              detail: `Turn ended (${res.stopReason})`,
            });
          }
        }
        if (workspaceRootRef.current) {
          const listResp = await acp.listSessions(workspaceRootRef.current);
          setSessions(ofRole(listResp.sessions));
        }
        await onTurnCompleted?.();
        return { stopReason: res.stopReason, receipt, failed: Boolean(runError) };
      } catch (err) {
        const msg = err instanceof Error ? err.message : "ACP prompt failed.";
        setVerification({ status: "failed", detail: msg });
        const card = err instanceof AcpRequestError ? parseAgentError(err.data) : null;
        if (card) {
          setTimeline((prev) => [...prev, { kind: "error", id: nextId("err"), error: card, prompt: trimmed }]);
        } else {
          setAgentError(msg);
        }
        return null;
      } finally {
        setPromptRunning(false);
        setPermissionQueue((prev) => prev.filter((item) => item.sessionId !== sessionId));
      }
    },
    [acp, nextId, ofRole, onTurnCompleted],
  );

  const cancelTurn = useCallback(() => {
    const sessionId = activeSessionRef.current;
    if (!sessionId) {
      return;
    }
    acp.cancelSession(sessionId);
  }, [acp]);

  const changeConfigOption = useCallback(
    async (configId: string, value: string) => {
      const sessionId = activeSessionRef.current;
      if (!sessionId) {
        return;
      }
      setAgentError("");
      try {
        const res = await acp.setConfigOption(sessionId, configId, value);
        setConfigOptions(res.configOptions);
      } catch (err) {
        setAgentError(err instanceof Error ? err.message : "Failed to update option.");
      }
    },
    [acp],
  );

  const respondPermission = useCallback(
    (requestId: number, optionId: string, pattern?: string) => {
      acp.respondToPermission(
        requestId,
        pattern
          ? { outcome: "selected", optionId, _meta: { agentForge: { pattern } } }
          : { outcome: "selected", optionId },
      );
      setPermissionQueue((prev) => prev.filter((item) => item.requestId !== requestId));
    },
    [acp],
  );

  /**
   * Go back to before turn `turn` (1-based): its files, its messages, or both.
   * A conversation rewind reloads the timeline from the bridge.
   */
  const rewindTurn = useCallback(
    async (turn: number, scope: RewindScope): Promise<RewindResult | null> => {
      const sessionId = activeSessionRef.current;
      if (!sessionId || !acp.listCheckpoints || !acp.rewind) {
        return null;
      }
      setAgentError("");
      try {
        const { checkpoints } = await acp.listCheckpoints(sessionId);
        const target = checkpoints.find((cp) => cp.turn === turn && cp.kind === "turn");
        if (!target) {
          setAgentError("This turn has no checkpoint, so it cannot be rewound. Turns are saved from now on.");
          return null;
        }
        const result = await acp.rewind(sessionId, target.id, scope);
        if (scope !== "code") {
          await selectSession(sessionId);
        }
        return result;
      } catch (err) {
        setAgentError(err instanceof Error ? err.message : "Rewind failed.");
        return null;
      }
    },
    [acp, selectSession],
  );

  /** Rename a session; the list reloads so every view shows the new title. */
  const renameSession = useCallback(
    async (sessionId: string, title: string): Promise<boolean> => {
      if (!acp.renameSession) return false;
      try {
        const res = await acp.renameSession(sessionId, title);
        setSessions((prev) =>
          prev.map((info) => (info.sessionId === sessionId ? { ...info, title: res.title } : info)),
        );
        return true;
      } catch (err) {
        setAgentError(err instanceof Error ? err.message : "Could not rename the session.");
        return false;
      }
    },
    [acp],
  );

  /**
   * Start a new session from turn `turn` (1-based) of the open one: its
   * messages up to that turn and, unless `code` is false, its files.
   */
  const forkSession = useCallback(
    async (turn: number, code = true): Promise<ForkResult | null> => {
      const sessionId = activeSessionRef.current;
      if (!sessionId || !acp.forkSession) return null;
      setAgentError("");
      try {
        const result = await acp.forkSession(sessionId, turn, code);
        await selectSession(result.sessionId);
        if (workspaceRootRef.current) {
          const listResp = await acp.listSessions(workspaceRootRef.current);
          setSessions(ofRole(listResp.sessions));
        }
        return result;
      } catch (err) {
        setAgentError(err instanceof Error ? err.message : "Could not fork the session.");
        return null;
      }
    },
    [acp, ofRole, selectSession],
  );

  const markDiffApplied = useCallback((diffId: string, applied: boolean) => {
    setDiffs((prev) =>
      prev.map((item) => (item.id === diffId ? { ...item, applied } : item)),
    );
  }, []);

  // A dropped connection (the bridge restarted, the laptop slept) reconnects with
  // backoff and reloads the open conversation, instead of leaving every action dead.
  useEffect(() => {
    if (connectionState === "connected") {
      reconnectAttemptRef.current = 0;
      return undefined;
    }
    if (connectionState !== "disconnected" && connectionState !== "error") return undefined;
    if (!wantConnectedRef.current || !workspaceRootRef.current) return undefined;
    let cancelled = false;
    const delay =
      RECONNECT_DELAYS_MS[Math.min(reconnectAttemptRef.current, RECONNECT_DELAYS_MS.length - 1)];
    const timer = setTimeout(() => {
      if (cancelled || !wantConnectedRef.current) return;
      reconnectAttemptRef.current += 1;
      void (async () => {
        try {
          await acp.connect();
          await acp.initialize();
          setPromptRunning(false);
          setAgentError("");
          const sid = activeSessionRef.current;
          if (sid) await selectSession(sid);
        } catch {
          // The state change from the failed attempt schedules the next one.
        }
      })();
    }, delay);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [acp, connectionState, selectSession]);

  const reset = useCallback(() => {
    wantConnectedRef.current = false;
    acp.disconnect();
    workspaceRootRef.current = "";
    activeSessionRef.current = null;
    toolTitlesRef.current.clear();
    turnFailedExecuteRef.current = false;
    setActiveSessionId(null);
    setSessions([]);
    setConfigOptions([]);
    setAvailableCommands([]);
    setPlanEntries([]);
    setTimeline([]);
    setDiffs([]);
    setVerification({ status: "idle", detail: "No verification run yet" });
    setPermissionQueue([]);
    setUsage(null);
    setNetwork(null);
    setPromptRunning(false);
    setAgentError("");
    setImageInputSupported(false);
    setModelHealth({ status: "unknown" });
  }, [acp]);

  return {
    connectionState,
    sessions,
    activeSessionId,
    configOptions,
    availableCommands,
    planEntries,
    timeline,
    diffs,
    verification,
    pendingPermission: permissionQueue[0] ?? null,
    pendingPermissionCount: permissionQueue.length,
    usage,
    network,
    turnNetworkOff,
    promptRunning,
    agentError,
    imageInputSupported,
    modelHealth,
    recheckModel,
    setAgentError,
    markDiffApplied,
    rewindTurn,
    canRewind: Boolean(acp.listCheckpoints && acp.rewind),
    renameSession,
    canRename: Boolean(acp.renameSession),
    forkSession,
    canFork: Boolean(acp.forkSession),
    /** Sessions with an approval waiting, by id. */
    waitingSessionIds: [...new Set(permissionQueue.map((item) => item.sessionId))],
    startSessionFlow,
    selectSession,
    createNewSession,
    submitPrompt,
    cancelTurn,
    changeConfigOption,
    respondPermission,
    reset,
  };
}
