import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ToolCallEntry } from "../components/ToolCallCard";
import type {
  ACPConnectionState,
  ACPReadFileHandler,
  ACPTransport,
  AvailableCommand,
  HeldFilesAction,
  HeldFilesContent,
  ModelHealth,
  NetworkStatus,
  PermissionRequest,
  PlanDocument,
  PlanEntry,
  PlanStepEdit,
  PromptContext,
  PromptImageInput,
  PromptOptions,
  SessionConfigOption,
  SessionInfo,
  SessionMoveResult,
  SessionRole,
  SessionUpdate,
  PresenceNotice,
  SessionPresence,
  AgentErrorInfo,
  TurnReceipt,
  UsageReport,
  RewindResult,
  RewindScope,
  ForkResult,
  SessionLoadResult,
  SessionMergeResult,
  SessionWorktreeInfo,
} from "../types/acp";
import { WATCHING_NOTE } from "../types/acp";
import { AcpRequestError } from "../services/acpClient";
import { genericAgentError, parseAgentError } from "../utils/agentError";
import { contextBlocks } from "../utils/mentions";
import { parseNetwork } from "../utils/network";
import { parseReceipt } from "../utils/receipt";
import { turnVerification } from "../utils/verification";
import type { PendingDiffItem, ReauthResult, VerificationSummary } from "../types/workspace";
import {
  BRIDGE_RESTARTED_NOTE,
  CONNECTION_LOST_NOTE,
  settleUnfinishedSteps,
} from "../utils/settleTurn";

/** How a turn sent with `submitPrompt` ended; `null` when it could not run. */
export interface TurnOutcome {
  stopReason: string;
  receipt: TurnReceipt | null;
  /** The run failed with an error card. */
  failed: boolean;
}

export type TimelineEntry =
  | {
      kind: "user";
      id: string;
      text: string;
      images?: PromptImageInput[];
      context?: PromptContext[];
      /** Who took the turn; the Agent when absent. */
      role?: SessionRole;
    }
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
  /** Sign in again after the bridge dropped, before reopening the socket. */
  reauthenticate?: () => Promise<ReauthResult>;
  /** The bridge came back with another token: the page must connect again. */
  onSignedOut?: () => void;
}

function sessionRole(info: SessionInfo | undefined): SessionRole {
  return info?._meta?.role === "supervisor" ? "supervisor" : "agent";
}

/** Older Studios opened a Super-Agent chat before you wrote in it: leave those out. */
function listed(sessions: SessionInfo[]): SessionInfo[] {
  return sessions.filter((info) => sessionRole(info) === "agent" || info._meta?.turnCount !== 0);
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

const EMPTY_TIMELINE: TimelineEntry[] = [];

/** Waits before each reconnect attempt; the last one repeats. */
const RECONNECT_DELAYS_MS = [1000, 2000, 5000, 10000, 30000];

export function useAcpSession({
  acp,
  onTurnCompleted,
  readFileBuffer,
  reauthenticate,
  onSignedOut,
}: UseAcpSessionOptions) {
  const [connectionState, setConnectionState] = useState<ACPConnectionState>(
    acp.getConnectionState(),
  );
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [configOptions, setConfigOptions] = useState<SessionConfigOption[]>([]);
  const [availableCommands, setAvailableCommands] = useState<AvailableCommand[]>([]);
  const [planEntries, setPlanEntries] = useState<PlanEntry[]>([]);
  /** Each session's editable plan document, by session id (#346). */
  const [plans, setPlans] = useState<Record<string, PlanDocument>>({});
  /** Each open session's timeline, so a session keeps streaming while another is shown. */
  const [timelines, setTimelines] = useState<Record<string, TimelineEntry[]>>({});
  /** Sessions with a turn in flight. */
  const [running, setRunning] = useState<Record<string, boolean>>({});
  /** Who is in each session, as the bridge last said. */
  const [presences, setPresences] = useState<Record<string, PresenceNotice>>({});
  /** This connection's name in those notices. */
  const [connectionId, setConnectionId] = useState("");
  const [diffs, setDiffs] = useState<PendingDiffItem[]>([]);
  const [verification, setVerification] = useState<VerificationSummary>({
    status: "idle",
    detail: "No verification run yet",
  });
  /** Each tool call's title and kind, so a diff it produces can be labelled. */
  const toolTitlesRef = useRef<Map<string, { title: string; kind: string }>>(new Map());
  const [permissionQueue, setPermissionQueue] = useState<PermissionRequest[]>([]);
  /** Who you picked for the next message, by session; until you pick, the last turn's agent. */
  const [pickedRoles, setPickedRoles] = useState<Record<string, SessionRole>>({});
  const [usage, setUsage] = useState<UsageReport | null>(null);
  const [network, setNetwork] = useState<NetworkStatus | null>(null);
  const [agentError, setAgentError] = useState("");
  const [imageInputSupported, setImageInputSupported] = useState(false);
  /** Signed in through a viewer's invite: this window reads and may stop, nothing more. */
  const [watching, setWatching] = useState(false);
  const [invited, setInvited] = useState(false);
  const watchingRef = useRef(false);
  const [modelHealth, setModelHealth] = useState<ModelHealth>({ status: "unknown" });
  const [healthNonce, setHealthNonce] = useState(0);

  const activeSessionRef = useRef<string | null>(null);
  const sessionsRef = useRef<SessionInfo[]>(sessions);
  sessionsRef.current = sessions;
  /** Sessions loaded on this connection: switching back to one needs no replay. */
  const loadedRef = useRef<Map<string, SessionConfigOption[]>>(new Map());
  /** Worktree of each session that has one, from session/new and session/load. */
  /** Folder each loaded session works in: without a project, one of its own. */
  const [folders, setFolders] = useState<Record<string, string>>({});
  const foldersRef = useRef(folders);
  foldersRef.current = folders;
  const [worktrees, setWorktrees] = useState<Record<string, SessionWorktreeInfo | null>>({});
  /** The chat was started and not reset, so a dropped connection comes back on its own. */
  const wantConnectedRef = useRef(false);
  const reconnectAttemptRef = useRef(0);
  /** Bumped to schedule another reconnect attempt while the bridge is still down. */
  const [retryTick, setRetryTick] = useState(0);
  const entryCounterRef = useRef(0);
  const workspaceRootRef = useRef("");

  useEffect(() => {
    activeSessionRef.current = activeSessionId;
  }, [activeSessionId]);

  useEffect(() => {
    if (!readFileBuffer) return undefined;
    acp.setReadFileHandler(readFileBuffer);
    return () => acp.setReadFileHandler(null);
  }, [acp, readFileBuffer]);

  const updateTimeline = useCallback(
    (sessionId: string, fn: (prev: TimelineEntry[]) => TimelineEntry[]) =>
      setTimelines((all) => ({ ...all, [sessionId]: fn(all[sessionId] ?? EMPTY_TIMELINE) })),
    [],
  );
  const setSessionRunning = useCallback(
    (sessionId: string, on: boolean) =>
      setRunning((all) => {
        if (Boolean(all[sessionId]) === on) return all;
        const next = { ...all };
        if (on) next[sessionId] = true;
        else delete next[sessionId];
        return next;
      }),
    [],
  );

  /** Note that a session is loaded, with its options and worktree. */
  const remember = useCallback((sessionId: string, result: SessionLoadResult) => {
    loadedRef.current.set(sessionId, result.configOptions);
    const tree = result._meta?.agentForge?.worktree ?? null;
    setWorktrees((all) => ({ ...all, [sessionId]: tree }));
    const folder = result._meta?.cwd || workspaceRootRef.current;
    setFolders((all) => (all[sessionId] === folder ? all : { ...all, [sessionId]: folder }));
    const me = result._meta?.agentForge?.stream?.connectionId;
    if (me) setConnectionId(me);
    // Opened while someone else's turn runs: show it as working.
    if (result._meta?.agentForge?.stream?.turnRunning) setSessionRunning(sessionId, true);
  }, [setSessionRunning]);

  /** The folder a session's paths are in; known from the list before it loads. */
  const folderOf = useCallback(
    (sessionId: string): string =>
      foldersRef.current[sessionId] ||
      sessionsRef.current.find((info) => info.sessionId === sessionId)?.cwd ||
      workspaceRootRef.current,
    [],
  );

  const nextId = useCallback((prefix: string): string => {
    entryCounterRef.current += 1;
    return `${prefix}-${entryCounterRef.current}`;
  }, []);

  const applySessionUpdate = useCallback(
    (sessionId: string, update: SessionUpdate) => {
      // Timelines update for every session; the rest only for the one on screen.
      const isActive = !activeSessionRef.current || sessionId === activeSessionRef.current;
      const setTimeline = (fn: (prev: TimelineEntry[]) => TimelineEntry[]) => updateTimeline(sessionId, fn);
      switch (update.sessionUpdate) {
        case "user_message_chunk": {
          const text = update.content.text;
          setTimeline((prev) => {
            const last = prev[prev.length - 1];
            if (last && last.kind === "user") {
              return [...prev.slice(0, -1), { ...last, text: last.text + text }];
            }
            const by = update._meta?.agentForge?.role;
            return [...prev, { kind: "user", id: nextId("usr"), text, ...(by ? { role: by } : {}) }];
          });
          break;
        }
        case "agent_message_chunk": {
          const text = update.content.text;
          // A reopened chat carries each turn's receipt and error card here (#561).
          const keptReceipt = parseReceipt(update._meta);
          const keptError = parseAgentError(update._meta);
          if (keptReceipt || keptError) {
            // The last replayed turn sets the Verify pill, as the live turn did (#713).
            if (isActive) setVerification(turnVerification(keptReceipt, keptError?.title ?? null, "end_turn"));
            setTimeline((prev) => {
              const prompt = [...prev].reverse().find((entry) => entry.kind === "user");
              return [
                ...prev,
                ...(keptReceipt ? [{ kind: "receipt" as const, id: nextId("rcpt"), receipt: keptReceipt }] : []),
                ...(keptError
                  ? [{ kind: "error" as const, id: nextId("err"), error: keptError, prompt: prompt?.kind === "user" ? prompt.text : "" }]
                  : []),
              ];
            });
          }
          if (!text) break;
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
          const incomingDiffs = (update.content ?? []).filter(
            (block): block is Extract<typeof block, { type: "diff" }> => block.type === "diff",
          );
          if (isActive && incomingDiffs.length > 0) {
            setDiffs((prev) => {
              const next = [...prev];
              for (const diffBlock of incomingDiffs) {
                const normPath = normalizeDiffPath(diffBlock.path, folderOf(sessionId));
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
          const doc = update._meta?.agentForge?.plan;
          if (doc && Array.isArray(doc.steps)) setPlans((all) => ({ ...all, [sessionId]: doc }));
          if (!isActive) break;
          setPlanEntries(update.entries);
          break;
        }
        case "available_commands_update": {
          if (!isActive) break;
          setAvailableCommands(update.availableCommands);
          break;
        }
        case "config_option_update": {
          loadedRef.current.set(sessionId, update.configOptions);
          if (!isActive) break;
          setConfigOptions(update.configOptions);
          break;
        }
        case "session_info_update": {
          const { title } = update;
          if (!title) break;
          setSessions((prev) => prev.map((info) => (info.sessionId === sessionId ? { ...info, title } : info)));
          break;
        }
        case "current_mode_update": {
          if (!isActive) break;
          setConfigOptions((prev) =>
            prev.map((opt) =>
              opt.id === "mode" ? { ...opt, currentValue: update.currentModeId } : opt,
            ),
          );
          break;
        }
      }
    },
    [folderOf, nextId, updateTimeline],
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
    const unsubTurn =
      acp.onTurn?.((notice) => {
        // A turn another window or teammate sent: its steps arrive as updates.
        const { sessionId } = notice;
        if (notice.state === "started") {
          setSessionRunning(sessionId, true);
          return;
        }
        setSessionRunning(sessionId, false);
        const receipt = parseReceipt(notice._meta);
        const runError = parseAgentError(notice._meta);
        updateTimeline(sessionId, (prev) => [
          ...settleUnfinishedSteps(prev),
          ...(receipt ? [{ kind: "receipt" as const, id: nextId("rcpt"), receipt }] : []),
          ...(runError ? [{ kind: "error" as const, id: nextId("err"), error: runError, prompt: "" }] : []),
        ]);
      }) ?? (() => {});
    const unsubPresence =
      acp.onPresence?.((notice) => {
        setPresences((all) => ({ ...all, [notice.sessionId]: notice }));
      }) ?? (() => {});
    // Someone else answered a question that also waits here, or it ran out.
    const unsubApproval =
      acp.onApprovalSettled?.((notice) => {
        setPermissionQueue((prev) =>
          prev.filter(
            (item) => item.sessionId !== notice.sessionId || item.toolCall.toolCallId !== notice.toolCallId,
          ),
        );
      }) ?? (() => {});
    const unsubConn = acp.onConnectionChange((state) => {
      setConnectionState(state);
      if ((state === "disconnected" || state === "error") && wantConnectedRef.current) {
        // The bridge cancels a turn when its socket closes: end it here too,
        // instead of leaving a spinner and a ticking timer.
        setRunning({});
        setTimelines((all) => {
          let changed = false;
          const next: Record<string, TimelineEntry[]> = {};
          for (const [sid, items] of Object.entries(all)) {
            next[sid] = settleUnfinishedSteps(items);
            changed ||= next[sid] !== items;
          }
          return changed ? next : all;
        });
        setAgentError(CONNECTION_LOST_NOTE);
      } else if (state === "connected") {
        setAgentError((prev) => (prev === CONNECTION_LOST_NOTE ? "" : prev));
      }
    });
    return () => {
      unsubUpdate();
      unsubPerm();
      unsubUsage();
      unsubTurn();
      unsubPresence();
      unsubApproval();
      unsubConn();
    };
  }, [acp, applySessionUpdate, nextId, setSessionRunning, updateTimeline]);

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
    async (workspaceRoot: string, options: { fresh?: boolean; session?: string } = {}) => {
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
      const viewer = init?._meta?.agentForge?.person?.role === "viewer";
      watchingRef.current = viewer;
      setWatching(viewer);
      setInvited(Boolean(init?._meta?.agentForge?.person));

      const listResp = await acp.listSessions(workspaceRoot || undefined);
      setSessions(listed(listResp.sessions));

      // Reopen the session on screen last (`session`), else the newest for this
      // folder, so a reload keeps the conversation instead of starting another
      // empty one (#452). `fresh` starts a new one, unless the newest is still empty.
      const open = listed(listResp.sessions).filter((info) => !info._meta?.archived);
      const newest: SessionInfo | undefined = open[0];
      const last = open.find((info) => info.sessionId === options.session) ?? newest;
      const resume = !options.fresh ? last : newest?._meta?.turnCount === 0 ? newest : undefined;
      if (workspaceRoot && resume) {
        activeSessionRef.current = resume.sessionId;
        setActiveSessionId(resume.sessionId);
        const loaded = await acp.loadSession(resume.sessionId, workspaceRoot);
        remember(resume.sessionId, loaded);
        setConfigOptions(loaded.configOptions);
        if (acp.getPlan) {
          const resumedId = resume.sessionId;
          void acp
            .getPlan(resumedId)
            .then((stored) => setPlans((all) => ({ ...all, [resumedId]: stored.plan })))
            .catch(() => undefined);
        }
      } else if (workspaceRoot) {
        const created = await acp.newSession(workspaceRoot);
        activeSessionRef.current = created.sessionId;
        setActiveSessionId(created.sessionId);
        remember(created.sessionId, created);
        setConfigOptions(created.configOptions);
        const refreshed = await acp.listSessions(workspaceRoot);
        setSessions(listed(refreshed.sessions));
      }
    },
    [acp, remember],
  );

  /**
   * Show a session. One already loaded on this connection is shown as it is,
   * still streaming if a turn runs; `reload` replays it from the bridge.
   */
  const selectSession = useCallback(
    async (sessionId: string, reload = false) => {
      if (!sessionId) {
        return;
      }
      setAgentError("");
      setDiffs([]);
      setPlanEntries([]);
      setUsage(null);
      setNetwork(null);
      setVerification({ status: "idle", detail: "Session loaded" });
      activeSessionRef.current = sessionId;
      setActiveSessionId(sessionId);
      const cached = reload ? undefined : loadedRef.current.get(sessionId);
      if (cached) {
        setConfigOptions(cached);
        return;
      }
      setTimelines((all) => ({ ...all, [sessionId]: [] }));
      try {
        const result = await acp.loadSession(sessionId, workspaceRootRef.current || undefined);
        remember(sessionId, result);
        if (activeSessionRef.current === sessionId) setConfigOptions(result.configOptions);
        if (acp.getPlan) {
          // Not awaited: an older bridge has no plans, and the session opens either way.
          void acp
            .getPlan(sessionId)
            .then((stored) => setPlans((all) => ({ ...all, [sessionId]: stored.plan })))
            .catch(() => undefined);
        }
      } catch (err) {
        setAgentError(err instanceof Error ? err.message : "Failed to load ACP session.");
      }
    },
    [acp, remember],
  );

  /** Start a session; `worktree` gives it its own branch and worktree (#345). */
  const createNewSession = useCallback(async (options: { worktree?: boolean } = {}) => {
    const cwd = workspaceRootRef.current;
    if (!cwd) {
      setAgentError("Workspace root is unavailable; reconnect bridge first.");
      return;
    }
    setAgentError("");
    setDiffs([]);
    setPlanEntries([]);
    setUsage(null);
    setNetwork(null);
    setVerification({ status: "idle", detail: "New session ready" });
    try {
      const created = options.worktree
        ? await acp.newSession(cwd, { worktree: true })
        : await acp.newSession(cwd);
      activeSessionRef.current = created.sessionId;
      setActiveSessionId(created.sessionId);
      remember(created.sessionId, created);
      setConfigOptions(created.configOptions);
      const listResp = await acp.listSessions(cwd);
      setSessions(listed(listResp.sessions));
    } catch (err) {
      setAgentError(err instanceof Error ? err.message : "Failed to create ACP session.");
    }
  }, [acp, remember]);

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
      if (watchingRef.current) {
        setAgentError(WATCHING_NOTE);
        return null;
      }
      if (context.length > 0) {
        options = { ...options, context: contextBlocks(context, folderOf(sessionId)) };
      }
      const by = options.role ?? "agent";
      const ownRole = sessionRole(sessionsRef.current.find((info) => info.sessionId === sessionId));
      options = { ...options, role: by === ownRole ? undefined : by };
      const sentImages = images.map(({ mimeType, data }) => ({ mimeType, data }));
      setAgentError("");
      setVerification({ status: "running", detail: "Running agent turn" });
      updateTimeline(sessionId, (prev) => [
        ...prev,
        {
          kind: "user",
          id: nextId("usr"),
          text: trimmed,
          role: by,
          ...(sentImages.length > 0 ? { images: sentImages } : {}),
          ...(context.length > 0 ? { context } : {}),
        },
      ]);
      setSessionRunning(sessionId, true);
      try {
        const res =
          options.dryRun || options.context || options.role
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
        if (receipt || runError) {
          updateTimeline(sessionId, (prev) => [
            ...prev,
            ...(receipt ? [{ kind: "receipt" as const, id: nextId("rcpt"), receipt }] : []),
            ...(runError ? [{ kind: "error" as const, id: nextId("err"), error: runError, prompt: trimmed }] : []),
          ]);
        }
        if (activeSessionRef.current === sessionId) {
          setVerification(turnVerification(receipt, runError?.title ?? null, res.stopReason));
        }
        if (workspaceRootRef.current) {
          const listResp = await acp.listSessions(workspaceRootRef.current);
          setSessions(listed(listResp.sessions));
        }
        await onTurnCompleted?.();
        return { stopReason: res.stopReason, receipt, failed: Boolean(runError) };
      } catch (err) {
        const msg = err instanceof Error ? err.message : "ACP prompt failed.";
        if (activeSessionRef.current === sessionId) setVerification({ status: "failed", detail: msg });
        const card = err instanceof AcpRequestError ? parseAgentError(err.data) : null;
        if (card) {
          updateTimeline(sessionId, (prev) => [...prev, { kind: "error", id: nextId("err"), error: card, prompt: trimmed }]);
        } else {
          setAgentError(msg);
        }
        return null;
      } finally {
        setSessionRunning(sessionId, false);
        updateTimeline(sessionId, (prev) => settleUnfinishedSteps(prev));
        setPermissionQueue((prev) => prev.filter((item) => item.sessionId !== sessionId));
      }
    },
    [acp, folderOf, nextId, onTurnCompleted, setSessionRunning, updateTimeline],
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
          await selectSession(sessionId, true);
        }
        return result;
      } catch (err) {
        setAgentError(err instanceof Error ? err.message : "Rewind failed.");
        return null;
      }
    },
    [acp, selectSession],
  );

  /**
   * Merge the open worktree session into the checked-out branch. On success
   * the session carries on in the user's folder.
   */
  const mergeSession = useCallback(async (): Promise<SessionMergeResult | null> => {
    const sessionId = activeSessionRef.current;
    if (!sessionId || !acp.mergeSession) return null;
    setAgentError("");
    try {
      const result = await acp.mergeSession(sessionId);
      if (result.status === "merged" || result.status === "no_changes") {
        setWorktrees((all) => ({ ...all, [sessionId]: null }));
      }
      if (workspaceRootRef.current) {
        const listResp = await acp.listSessions(workspaceRootRef.current);
        setSessions(listed(listResp.sessions));
      }
      return result;
    } catch (err) {
      setAgentError(err instanceof Error ? err.message : "Could not merge the session.");
      return null;
    }
  }, [acp]);

  /** Rename a session; the list reloads so every view shows the new title. */
  /** Run a plan change on the open session and keep the document it returns. */
  const changePlan = useCallback(
    async (
      change: (sessionId: string) => Promise<{ sessionId: string; plan: PlanDocument }> | undefined,
    ): Promise<boolean> => {
      const sessionId = activeSessionRef.current;
      if (!sessionId) return false;
      try {
        const res = await change(sessionId);
        if (!res) return false;
        setPlans((all) => ({ ...all, [res.sessionId]: res.plan }));
        return true;
      } catch (err) {
        setAgentError(err instanceof Error ? err.message : "Could not change the plan.");
        return false;
      }
    },
    [],
  );

  const editPlan = useCallback(
    (steps: PlanStepEdit[]) => changePlan((sessionId) => acp.editPlan?.(sessionId, steps)),
    [acp, changePlan],
  );

  const commentOnPlan = useCallback(
    (stepId: string, text: string) =>
      changePlan((sessionId) => acp.commentOnPlan?.(sessionId, stepId, { text })),
    [acp, changePlan],
  );

  const removePlanComment = useCallback(
    (stepId: string, commentId: string) =>
      changePlan((sessionId) => acp.commentOnPlan?.(sessionId, stepId, { removeCommentId: commentId })),
    [acp, changePlan],
  );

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

  const readHeldFiles = useCallback(
    async (id: string): Promise<HeldFilesContent> => {
      const sessionId = activeSessionRef.current;
      if (!acp.readHeldFiles || !sessionId) throw new Error("Open the conversation again, then try once more.");
      return acp.readHeldFiles(sessionId, id);
    },
    [acp],
  );

  /** Keep or remove held files; resolves to what went wrong, or "" when it worked. */
  const answerHeldFiles = useCallback(
    async (id: string, action: HeldFilesAction): Promise<string> => {
      const sessionId = activeSessionRef.current;
      if (!acp.answerHeldFiles || !sessionId) return "Open the conversation again, then try once more.";
      try {
        await acp.answerHeldFiles(sessionId, id, action);
        return "";
      } catch (err) {
        return err instanceof Error ? err.message : "That did not work.";
      }
    },
    [acp],
  );

  const refreshSessions = useCallback(async (): Promise<SessionInfo[]> => {
    const { sessions: all } = await acp.listSessions(workspaceRootRef.current || undefined);
    const next = listed(all);
    setSessions(next);
    return next;
  }, [acp]);

  /** Show a session this view may not have listed yet, such as one just moved here. */
  const openSession = useCallback(
    async (sessionId: string) => {
      try {
        await refreshSessions();
      } catch {
        // The session opens all the same; the list catches up later.
      }
      if (activeSessionRef.current !== sessionId) await selectSession(sessionId, true);
    },
    [refreshSessions, selectSession],
  );

  /** After a session left the list: show the newest one still there, or a new one. */
  const leaveSession = useCallback(
    async (sessionId: string) => {
      const rest = await refreshSessions();
      if (activeSessionRef.current !== sessionId) return;
      const next = rest.find((info) => info.sessionId !== sessionId && !info._meta?.archived);
      if (next) await selectSession(next.sessionId);
      else await createNewSession();
    },
    [createNewSession, refreshSessions, selectSession],
  );

  const forgetSession = useCallback((sessionId: string) => {
    loadedRef.current.delete(sessionId);
    const without = <T,>(all: Record<string, T>): Record<string, T> => {
      const next = { ...all };
      delete next[sessionId];
      return next;
    };
    setTimelines(without);
    setPlans(without);
    setPickedRoles(without);
    setWorktrees(without);
  }, []);

  /** Put a session away, or bring it back. */
  const archiveSession = useCallback(
    async (sessionId: string, archived: boolean): Promise<boolean> => {
      if (!acp.archiveSession) return false;
      setAgentError("");
      try {
        await acp.archiveSession(sessionId, archived);
        if (archived) await leaveSession(sessionId);
        else await refreshSessions();
        return true;
      } catch (err) {
        setAgentError(err instanceof Error ? err.message : "Could not archive the session.");
        return false;
      }
    },
    [acp, leaveSession, refreshSessions],
  );

  /** Delete a session for good. */
  const deleteSession = useCallback(
    async (sessionId: string): Promise<boolean> => {
      if (!acp.deleteSession) return false;
      setAgentError("");
      try {
        await acp.deleteSession(sessionId);
        await leaveSession(sessionId);
        forgetSession(sessionId);
        return true;
      } catch (err) {
        setAgentError(err instanceof Error ? err.message : "Could not delete the session.");
        return false;
      }
    },
    [acp, forgetSession, leaveSession],
  );

  /** Move a conversation without a project into the folder `path`. Errors reach the caller. */
  const moveSession = useCallback(
    async (sessionId: string, path: string): Promise<SessionMoveResult> => {
      if (!acp.moveSession) throw new Error("This bridge cannot move conversations.");
      const moved = await acp.moveSession(sessionId, path);
      try {
        await leaveSession(sessionId);
      } catch (err) {
        // It moved all the same: only this list is behind.
        setAgentError(err instanceof Error ? err.message : "Could not reload the conversations.");
      }
      forgetSession(sessionId);
      return moved;
    },
    [acp, forgetSession, leaveSession],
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
        await selectSession(result.sessionId, true);
        if (workspaceRootRef.current) {
          const listResp = await acp.listSessions(workspaceRootRef.current);
          setSessions(listed(listResp.sessions));
        }
        return result;
      } catch (err) {
        setAgentError(err instanceof Error ? err.message : "Could not fork the session.");
        return null;
      }
    },
    [acp, selectSession],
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
          // A restarted bridge forgot the page's session: sign in again first.
          const auth = reauthenticate ? await reauthenticate() : "ok";
          if (cancelled) return;
          if (auth === "rejected") {
            wantConnectedRef.current = false;
            setAgentError(BRIDGE_RESTARTED_NOTE);
            onSignedOut?.();
            return;
          }
          if (auth === "unreachable") {
            setRetryTick((n) => n + 1);
            return;
          }
          await acp.connect();
          await acp.initialize();
          setRunning({});
          loadedRef.current.clear();
          setAgentError("");
          const sid = activeSessionRef.current;
          if (sid) await selectSession(sid, true);
        } catch {
          // The state change from the failed attempt schedules the next one.
        }
      })();
    }, delay);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [acp, connectionState, onSignedOut, reauthenticate, retryTick, selectSession]);

  /** Reconnect a chat that gave up when the bridge refused to renew the sign-in. */
  const resumeConnection = useCallback(() => {
    if (!workspaceRootRef.current) return;
    wantConnectedRef.current = true;
    reconnectAttemptRef.current = 0;
    setRetryTick((n) => n + 1);
  }, []);

  const reset = useCallback(() => {
    wantConnectedRef.current = false;
    acp.disconnect();
    workspaceRootRef.current = "";
    activeSessionRef.current = null;
    toolTitlesRef.current.clear();
    setActiveSessionId(null);
    setSessions([]);
    setConfigOptions([]);
    setAvailableCommands([]);
    setPlanEntries([]);
    setPlans({});
    setTimelines({});
    setPickedRoles({});
    loadedRef.current.clear();
    setWorktrees({});
    setFolders({});
    setDiffs([]);
    setVerification({ status: "idle", detail: "No verification run yet" });
    setPermissionQueue([]);
    setUsage(null);
    setNetwork(null);
    setRunning({});
    setAgentError("");
    setImageInputSupported(false);
    setModelHealth({ status: "unknown" });
  }, [acp]);

  const stored = (activeSessionId && timelines[activeSessionId]) || EMPTY_TIMELINE;
  const ownRole = sessionRole(sessions.find((info) => info.sessionId === activeSessionId));
  // The bridge names a turn's agent only when it differs from the session's own.
  const timeline = useMemo(
    () =>
      ownRole === "agent"
        ? stored
        : stored.map((entry) => (entry.kind === "user" && !entry.role ? { ...entry, role: ownRole } : entry)),
    [ownRole, stored],
  );
  const lastTurnRole = useMemo(() => {
    const last = timeline.filter((entry) => entry.kind === "user").at(-1);
    return last?.kind === "user" ? (last.role ?? "agent") : ownRole;
  }, [ownRole, timeline]);
  const turnRole = (activeSessionId && pickedRoles[activeSessionId]) || lastTurnRole;
  /** Pick who takes the next message of the open conversation; nothing is sent. */
  const setTurnRole = useCallback((next: SessionRole) => {
    const sessionId = activeSessionRef.current;
    if (sessionId) setPickedRoles((all) => ({ ...all, [sessionId]: next }));
  }, []);
  const promptRunning = Boolean(activeSessionId && running[activeSessionId]);
  const activePresence = activeSessionId ? presences[activeSessionId] : undefined;
  const presence: SessionPresence | null = useMemo(() => {
    if (!activePresence || !connectionId) return null;
    const rest = activePresence.participants.filter((p) => p.id !== connectionId);
    const others = rest.length;
    if (others === 0) return null;
    const driving = activePresence.driver === connectionId;
    const who = rest.filter((p) => p.role).map((p) => (p.name ? `${p.name} (${p.role})` : `${p.role}`));
    const role = activePresence.participants.find((p) => p.id === connectionId)?.role;
    return {
      others,
      driving,
      taken: Boolean(activePresence.driver) && !driving,
      ...(who.length > 0 ? { who } : {}),
      ...(role ? { role } : {}),
    };
  }, [activePresence, connectionId]);
  /** Take the open session's seat, so this window's messages are the ones taken. */
  const takeOver = useCallback(async () => {
    const sessionId = activeSessionRef.current;
    if (!sessionId || !acp.takeOver) return;
    try {
      await acp.takeOver(sessionId);
      setAgentError("");
    } catch (err) {
      setAgentError(err instanceof Error ? err.message : "Could not take over.");
    }
  }, [acp]);
  // Read from the open chat, so switching to one that is still working shows it.
  const shownVerification: VerificationSummary = promptRunning
    ? { status: "running", detail: "The agent is working" }
    : verification;
  const activeQueue = permissionQueue.filter((item) => item.sessionId === activeSessionId);

  return {
    connectionState,
    sessions,
    activeSessionId,
    configOptions,
    availableCommands,
    planEntries,
    /** The open session's plan document; null before the agent writes one. */
    plan: (activeSessionId && plans[activeSessionId]) || null,
    editPlan,
    commentOnPlan,
    removePlanComment,
    canEditPlan: Boolean(acp.editPlan && acp.commentOnPlan),
    timeline,
    turnRole,
    setTurnRole,
    diffs,
    verification: shownVerification,
    pendingPermission: activeQueue[0] ?? null,
    pendingPermissionCount: activeQueue.length,
    /** Approvals waiting in every session, shown or not. */
    totalPendingPermissions: permissionQueue.length,
    /** Sessions with a turn running, shown or not. */
    runningSessionIds: Object.keys(running),
    /** The open session's own worktree, if it has one. */
    activeWorktree: (activeSessionId && worktrees[activeSessionId]) || null,
    /** Folder the open session works in; "" until it has loaded. */
    activeFolder: (activeSessionId && folders[activeSessionId]) || "",
    mergeSession,
    canMerge: Boolean(acp.mergeSession),
    canCompare: Boolean(acp.sessionReceipts),
    usage,
    network,
    turnNetworkOff,
    promptRunning,
    presence,
    watching,
    takeOver,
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
    readHeldFiles,
    answerHeldFiles,
    /** Only the owner decides about held files. */
    canAnswerHeldFiles: Boolean(acp.answerHeldFiles) && !invited,
    openSession,
    archiveSession,
    canArchive: Boolean(acp.archiveSession),
    deleteSession,
    canDelete: Boolean(acp.deleteSession),
    moveSession,
    canMove: Boolean(acp.moveSession),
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
    resumeConnection,
    reset,
  };
}
