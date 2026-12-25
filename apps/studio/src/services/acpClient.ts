import type {
  ACPConnectionListener,
  PlanDocument,
  PlanStepEdit,
  ACPConnectionState,
  ACPPermissionListener,
  ACPReadFileHandler,
  ACPTransport,
  ACPUpdateListener,
  ACPUsageListener,
  InitializeResult,
  CheckpointInfo,
  HeldFilesAction,
  HeldFilesContent,
  ModelCheckResult,
  NetworkStatus,
  RewindResult,
  ChangesResult,
  HunkReviewResult,
  RewindScope,
  PermissionOption,
  PermissionPolicy,
  PermissionOutcome,
  PromptImageInput,
  PromptOptions,
  SessionConfigOption,
  SessionListResult,
  SessionLoadResult,
  SessionNewResult,
  SessionRole,
  SessionPromptResult,
  SessionUpdate,
  UsageReport,
  AttributionResult,
  ForkResult,
  SessionMergeResult,
  SessionMoveResult,
  SessionTurnReceipt,
} from "../types/acp";
import {
  ACCEPT_HUNKS_METHOD,
  ATTRIBUTION_METHOD,
  FORK_SESSION_METHOD,
  HELD_FILES_METHOD,
  MERGE_SESSION_METHOD,
  RENAME_SESSION_METHOD,
  ARCHIVE_SESSION_METHOD,
  DELETE_SESSION_METHOD,
  MOVE_SESSION_METHOD,
  SESSION_RECEIPTS_METHOD,
  PLAN_COMMENT_METHOD,
  PLAN_EDIT_METHOD,
  PLAN_GET_METHOD,
  CHECK_MODEL_METHOD,
  NETWORK_METHOD,
  CLEAR_ATTRIBUTION_METHOD,
  DIFF_METHOD,
  LIST_CHECKPOINTS_METHOD,
  REJECT_HUNKS_METHOD,
  STAGED_METHOD,
  REWIND_METHOD,
  USAGE_NOTIFICATION,
  TURN_NOTIFICATION,
  PRESENCE_NOTIFICATION,
  APPROVAL_NOTIFICATION,
  type ACPPresenceListener,
  type ACPApprovalListener,
  type ApprovalSettled,
  type PresenceNotice,
  type ACPTurnListener,
  type TurnNotice,
} from "../types/acp";
import { heldContent } from "../utils/receipt";

const ACP_PROTOCOL_VERSION = 1;
const DEFAULT_BATCH_INTERVAL_MS = 16;
const FORBIDDEN_QUERY_KEY_PATTERN = /(^|[?&])(token|api_key|access_token|auth)=/i;


/** Thrown by a call made while the socket is down; cleared once it reconnects. */
export const NOT_CONNECTED_MESSAGE =
  "Not connected to Agent Forge Studio. It reconnects on its own; try again in a moment.";
export type WebSocketLike = {
  readyState: number;
  send(data: string): void;
  close(code?: number, reason?: string): void;
  addEventListener(type: "open", listener: () => void): void;
  addEventListener(type: "message", listener: (ev: { data: unknown }) => void): void;
  addEventListener(type: "close", listener: (ev: { code?: number; reason?: string }) => void): void;
  addEventListener(type: "error", listener: () => void): void;
};

export type WebSocketConstructor = new (url: string) => WebSocketLike;

export interface WebSocketACPClientOptions {
  url?: string;
  webSocketFactory?: WebSocketConstructor;
  batchIntervalMs?: number;
}

interface PendingRpc {
  resolve: (value: unknown) => void;
  reject: (reason: Error) => void;
}

interface BufferedDelta {
  sessionId: string;
  text: string;
  timer: ReturnType<typeof setTimeout> | null;
}

interface RpcErrorObject {
  code?: number;
  message?: string;
  data?: unknown;
}

interface RpcFrame {
  jsonrpc?: string;
  id?: number | string;
  method?: string;
  params?: Record<string, unknown>;
  result?: unknown;
  error?: RpcErrorObject | null;
}

export function resolveDefaultAcpWsUrl(): string {
  if (typeof window === "undefined" || !window.location) {
    return "ws://127.0.0.1:8765/ws/acp";
  }
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}/ws/acp`;
}

function assertSafeWsUrl(rawUrl: string): string {
  if (FORBIDDEN_QUERY_KEY_PATTERN.test(rawUrl)) {
    throw new Error("Credentials must never be passed in WebSocket URL query parameters.");
  }
  return rawUrl;
}

/**
 * Typed ACP JSON-RPC 2.0 WebSocket client with frame-coalesced delta streaming
 * and bidirectional server-request handling (`session/request_permission`, `fs/read_text_file`).
 */
function parsePolicy(meta: unknown): PermissionPolicy | undefined {
  const raw = (meta as { agentForge?: { policy?: Record<string, unknown> } } | undefined)?.agentForge
    ?.policy;
  if (!raw || typeof raw !== "object") {
    return undefined;
  }
  const text = (key: string): string => (typeof raw[key] === "string" ? (raw[key] as string) : "");
  return {
    category: text("category"),
    reason: text("reason"),
    rule: text("rule"),
    mode: text("mode"),
    suggestedPattern: text("suggestedPattern") || undefined,
    ...(Array.isArray(raw.privateDetails) && raw.privateDetails.length > 0
      ? { privateDetails: raw.privateDetails as PermissionPolicy["privateDetails"] }
      : {}),
  };
}

function parseUsageReport(params: Record<string, unknown>): UsageReport | null {
  const raw = params.usage as Record<string, unknown> | undefined;
  if (typeof params.sessionId !== "string" || !raw || typeof raw !== "object") {
    return null;
  }
  const num = (key: string): number => (typeof raw[key] === "number" ? (raw[key] as number) : 0);
  const limit = (key: string): number | null =>
    typeof raw[key] === "number" && (raw[key] as number) > 0 ? (raw[key] as number) : null;
  const cheaper = Array.isArray(params.cheaperModels) ? params.cheaperModels : [];
  return {
    sessionId: params.sessionId,
    runId: typeof params.runId === "string" ? params.runId : "",
    usage: {
      totalTokens: num("total_tokens"),
      budgetTokens: num(typeof raw.budget_tokens === "number" ? "budget_tokens" : "total_tokens"),
      promptTokens: num("prompt_tokens"),
      completionTokens: num("completion_tokens"),
      costUsd: num("cost_usd"),
      elapsedSeconds: num("elapsed_seconds"),
      llmCalls: num("llm_calls"),
      contextTokens: num("context_tokens"),
      contextWindow: limit("context_window"),
      maxTokens: limit("max_tokens"),
      maxCostUsd: limit("max_cost_usd"),
      maxDurationSeconds: limit("max_duration_seconds"),
      model: typeof raw.model === "string" ? raw.model : "",
    },
    cheaperModels: cheaper.flatMap((item) => {
      const option = item as { value?: unknown; name?: unknown };
      return typeof option.value === "string"
        ? [{ value: option.value, name: typeof option.name === "string" ? option.name : option.value }]
        : [];
    }),
  };
}

/** A JSON-RPC error response, with the agent's `data` (Agent Forge puts error cards there). */
export class AcpRequestError extends Error {
  readonly data: unknown;

  constructor(message: string, data?: unknown) {
    super(message);
    this.name = "AcpRequestError";
    this.data = data;
  }
}

export class WebSocketACPClient implements ACPTransport {
  private readonly url: string;
  private readonly createSocket: WebSocketConstructor;
  private readonly batchIntervalMs: number;

  private ws: WebSocketLike | null = null;
  private connectionState: ACPConnectionState = "disconnected";
  private nextRequestId = 1;
  private pendingRequests = new Map<number, PendingRpc>();
  private updateListeners = new Set<ACPUpdateListener>();
  private usageListeners = new Set<ACPUsageListener>();
  private turnListeners = new Set<ACPTurnListener>();
  private presenceListeners = new Set<ACPPresenceListener>();
  private approvalListeners = new Set<ACPApprovalListener>();
  /** The digest each waiting approval must repeat, by request id (RFC-018). */
  private approvalDigests = new Map<number, string>();
  private permissionListeners = new Set<ACPPermissionListener>();
  private connectionListeners = new Set<ACPConnectionListener>();
  private readFileHandler: ACPReadFileHandler | null = null;
  private deltaBuffer: BufferedDelta | null = null;

  constructor(options: WebSocketACPClientOptions = {}) {
    this.url = assertSafeWsUrl(options.url ?? resolveDefaultAcpWsUrl());
    this.createSocket =
      options.webSocketFactory ?? (globalThis.WebSocket as unknown as WebSocketConstructor);
    this.batchIntervalMs = Math.max(0, options.batchIntervalMs ?? DEFAULT_BATCH_INTERVAL_MS);
  }

  getConnectionState(): ACPConnectionState {
    return this.connectionState;
  }

  private setConnectionState(state: ACPConnectionState, detail?: string): void {
    this.connectionState = state;
    for (const listener of this.connectionListeners) {
      listener(state, detail);
    }
  }

  onSessionUpdate(listener: ACPUpdateListener): () => void {
    this.updateListeners.add(listener);
    return () => {
      this.updateListeners.delete(listener);
    };
  }

  onUsage(listener: ACPUsageListener): () => void {
    this.usageListeners.add(listener);
    return () => {
      this.usageListeners.delete(listener);
    };
  }

  onPresence(listener: ACPPresenceListener): () => void {
    this.presenceListeners.add(listener);
    return () => {
      this.presenceListeners.delete(listener);
    };
  }

  onApprovalSettled(listener: ACPApprovalListener): () => void {
    this.approvalListeners.add(listener);
    return () => {
      this.approvalListeners.delete(listener);
    };
  }

  async takeOver(sessionId: string): Promise<{ driver: string }> {
    return this.call<{ driver: string }>("_agentforge/session/take_over", { sessionId });
  }

  /** Hear when another connection starts or ends a turn of a followed session. */
  onTurn(listener: ACPTurnListener): () => void {
    this.turnListeners.add(listener);
    return () => {
      this.turnListeners.delete(listener);
    };
  }

  onPermissionRequest(listener: ACPPermissionListener): () => void {
    this.permissionListeners.add(listener);
    return () => {
      this.permissionListeners.delete(listener);
    };
  }

  onConnectionChange(listener: ACPConnectionListener): () => void {
    this.connectionListeners.add(listener);
    return () => {
      this.connectionListeners.delete(listener);
    };
  }

  setReadFileHandler(handler: ACPReadFileHandler | null): void {
    this.readFileHandler = handler;
  }

  async connect(): Promise<void> {
    if (this.ws && this.connectionState === "connected") {
      return;
    }
    this.setConnectionState("connecting");
    assertSafeWsUrl(this.url);

    await new Promise<void>((resolve, reject) => {
      const socket = new this.createSocket(this.url);
      this.ws = socket;
      let settled = false;

      socket.addEventListener("open", () => {
        if (settled) {
          return;
        }
        settled = true;
        this.setConnectionState("connected");
        resolve();
      });

      socket.addEventListener("message", (ev) => {
        this.handleRawMessage(ev.data);
      });

      socket.addEventListener("error", () => {
        if (!settled) {
          settled = true;
          this.setConnectionState("error", "ACP WebSocket connection error");
          reject(new Error("ACP WebSocket connection failed."));
          return;
        }
        this.setConnectionState("error", "ACP WebSocket error");
      });

      socket.addEventListener("close", (ev) => {
        this.flushBufferedDeltas();
        const reason = ev.reason || (ev.code ? `closed (${ev.code})` : "closed");
        this.ws = null;
        this.rejectAllPending(new Error(`ACP WebSocket ${reason}`));
        if (!settled) {
          settled = true;
          this.setConnectionState("error", reason);
          reject(new Error(`ACP WebSocket closed before connecting: ${reason}`));
          return;
        }
        this.setConnectionState("disconnected", reason);
      });
    });
  }

  disconnect(): void {
    this.flushBufferedDeltas();
    const socket = this.ws;
    this.ws = null;
    this.rejectAllPending(new Error("ACP client disconnected"));
    if (socket) {
      socket.close(1000, "client disconnect");
    }
    if (this.connectionState !== "disconnected") {
      this.setConnectionState("disconnected");
    }
  }

  private rejectAllPending(err: Error): void {
    for (const [reqId, pending] of this.pendingRequests.entries()) {
      this.pendingRequests.delete(reqId);
      pending.reject(err);
    }
  }

  private sendFrame(payload: Record<string, unknown>): void {
    if (!this.ws) {
      throw new Error(NOT_CONNECTED_MESSAGE);
    }
    this.ws.send(JSON.stringify(payload));
  }

  private call<T>(method: string, params: Record<string, unknown>): Promise<T> {
    const id = this.nextRequestId++;
    return new Promise<T>((resolve, reject) => {
      this.pendingRequests.set(id, {
        resolve: (value) => resolve(value as T),
        reject,
      });
      try {
        this.sendFrame({
          jsonrpc: "2.0",
          id,
          method,
          params,
        });
      } catch (err) {
        this.pendingRequests.delete(id);
        reject(err instanceof Error ? err : new Error("Failed to send ACP request."));
      }
    });
  }

  async initialize(): Promise<InitializeResult> {
    return this.call<InitializeResult>("initialize", {
      protocolVersion: ACP_PROTOCOL_VERSION,
      clientCapabilities: {
        fs: { readTextFile: true, writeTextFile: false },
        terminal: false,
      },
      clientInfo: {
        name: "agent-forge-studio",
        version: "0.1.0",
        title: "Agent Forge Studio",
      },
    });
  }

  async listSessions(cwd?: string, cursor?: string): Promise<SessionListResult> {
    const params: Record<string, unknown> = {};
    if (cwd) {
      params.cwd = cwd;
    }
    if (cursor) {
      params.cursor = cursor;
    }
    return this.call<SessionListResult>("session/list", params);
  }

  async newSession(
    cwd: string,
    options: { role?: SessionRole; worktree?: boolean } = {},
  ): Promise<SessionNewResult> {
    const params: Record<string, unknown> = { cwd, mcpServers: [] };
    const forge: Record<string, unknown> = {};
    if (options.role && options.role !== "agent") forge.role = options.role;
    if (options.worktree) forge.worktree = true;
    if (Object.keys(forge).length > 0) {
      params._meta = { agentForge: forge };
    }
    return this.call<SessionNewResult>("session/new", params);
  }

  async loadSession(sessionId: string, cwd?: string): Promise<SessionLoadResult> {
    const params: Record<string, unknown> = { sessionId, mcpServers: [] };
    if (cwd) {
      params.cwd = cwd;
    }
    return this.call<SessionLoadResult>("session/load", params);
  }

  async sendPrompt(
    sessionId: string,
    text: string,
    images: PromptImageInput[] = [],
    options: PromptOptions = {},
  ): Promise<SessionPromptResult> {
    const prompt: Array<Record<string, unknown>> = images.map((img) => ({
      type: "image",
      mimeType: img.mimeType,
      data: img.data,
    }));
    if (text) {
      prompt.push({ type: "text", text });
    }
    prompt.push(...(options.context ?? []));
    const params: Record<string, unknown> = { sessionId, prompt };
    const forge: Record<string, unknown> = {};
    if (options.dryRun) forge.dryRun = true;
    if (options.role) forge.role = options.role;
    if (Object.keys(forge).length > 0) {
      params._meta = { agentForge: forge };
    }
    return this.call<SessionPromptResult>("session/prompt", params);
  }

  async checkModel(sessionId: string): Promise<ModelCheckResult> {
    return this.call<ModelCheckResult>(CHECK_MODEL_METHOD, { sessionId });
  }

  async renameSession(sessionId: string, title: string): Promise<{ sessionId: string; title: string }> {
    return this.call(RENAME_SESSION_METHOD, { sessionId, title });
  }

  async readHeldFiles(sessionId: string, id: string): Promise<HeldFilesContent> {
    return heldContent(await this.call(HELD_FILES_METHOD, { sessionId, id, action: "show" }));
  }

  async answerHeldFiles(
    sessionId: string,
    id: string,
    action: HeldFilesAction,
  ): Promise<{ id: string; paths: string[] }> {
    return this.call(HELD_FILES_METHOD, { sessionId, id, action });
  }

  async archiveSession(sessionId: string, archived: boolean): Promise<{ sessionId: string; archived: boolean }> {
    return this.call(ARCHIVE_SESSION_METHOD, { sessionId, archived });
  }

  async deleteSession(sessionId: string): Promise<{ sessionId: string }> {
    return this.call(DELETE_SESSION_METHOD, { sessionId });
  }

  async moveSession(sessionId: string, path: string): Promise<SessionMoveResult> {
    return this.call<SessionMoveResult>(MOVE_SESSION_METHOD, { sessionId, path });
  }

  async forkSession(sessionId: string, turn: number, code = true): Promise<ForkResult> {
    return this.call<ForkResult>(FORK_SESSION_METHOD, { sessionId, turn, code });
  }

  async mergeSession(sessionId: string): Promise<SessionMergeResult> {
    return this.call<SessionMergeResult>(MERGE_SESSION_METHOD, { sessionId });
  }

  async sessionReceipts(sessionId: string): Promise<{ sessionId: string; turns: SessionTurnReceipt[] }> {
    return this.call(SESSION_RECEIPTS_METHOD, { sessionId });
  }

  async getPlan(sessionId: string): Promise<{ sessionId: string; plan: PlanDocument }> {
    return this.call(PLAN_GET_METHOD, { sessionId });
  }

  async editPlan(sessionId: string, steps: PlanStepEdit[]): Promise<{ sessionId: string; plan: PlanDocument }> {
    return this.call(PLAN_EDIT_METHOD, { sessionId, steps });
  }

  async commentOnPlan(
    sessionId: string,
    stepId: string,
    change: { text: string } | { removeCommentId: string },
  ): Promise<{ sessionId: string; plan: PlanDocument }> {
    return this.call(PLAN_COMMENT_METHOD, { sessionId, stepId, ...change });
  }

  async listCheckpoints(sessionId: string): Promise<{ enabled: boolean; checkpoints: CheckpointInfo[] }> {
    return this.call(LIST_CHECKPOINTS_METHOD, { sessionId });
  }

  async rewind(sessionId: string, checkpointId: string, scope: RewindScope): Promise<RewindResult> {
    return this.call<RewindResult>(REWIND_METHOD, { sessionId, checkpointId, scope });
  }

  async changes(sessionId: string): Promise<ChangesResult> {
    return this.call<ChangesResult>(DIFF_METHOD, { sessionId });
  }

  async reviewHunks(sessionId: string, hunkIds: string[], accept: boolean): Promise<HunkReviewResult> {
    return this.call<HunkReviewResult>(accept ? ACCEPT_HUNKS_METHOD : REJECT_HUNKS_METHOD, {
      sessionId,
      hunks: hunkIds,
    });
  }

  async setStaged(sessionId: string, enabled: boolean, discard = false): Promise<{ staged: boolean; workDir: string }> {
    return this.call(STAGED_METHOD, { sessionId, enabled, discard });
  }

  async attribution(sessionId: string, path: string): Promise<AttributionResult> {
    return this.call<AttributionResult>(ATTRIBUTION_METHOD, { sessionId, path });
  }

  async clearAttribution(sessionId: string): Promise<{ cleared: boolean }> {
    return this.call(CLEAR_ATTRIBUTION_METHOD, { sessionId });
  }

  async network(sessionId: string, mode?: "off"): Promise<NetworkStatus> {
    return this.call<NetworkStatus>(NETWORK_METHOD, mode ? { sessionId, mode } : { sessionId });
  }

  cancelSession(sessionId: string): void {
    this.sendFrame({
      jsonrpc: "2.0",
      method: "session/cancel",
      params: { sessionId },
    });
  }

  async setConfigOption(
    sessionId: string,
    configId: string,
    value: string,
  ): Promise<{ configOptions: SessionConfigOption[] }> {
    return this.call<{ configOptions: SessionConfigOption[] }>("session/set_config_option", {
      sessionId,
      configId,
      value,
    });
  }

  async setMode(sessionId: string, modeId: string): Promise<void> {
    await this.call<Record<string, unknown>>("session/set_mode", { sessionId, modeId });
  }

  respondToPermission(requestId: number, outcome: PermissionOutcome): void {
    // The answer names the exact action it is for; the bridge ignores one that does not.
    const digest = this.approvalDigests.get(requestId);
    this.approvalDigests.delete(requestId);
    const named = outcome as PermissionOutcome & { _meta?: { agentForge?: Record<string, unknown> } };
    const signed =
      digest && outcome.outcome === "selected"
        ? { ...named, _meta: { agentForge: { ...named._meta?.agentForge, digest } } }
        : outcome;
    this.sendFrame({
      jsonrpc: "2.0",
      id: requestId,
      result: { outcome: signed },
    });
  }

  private emitUpdate(sessionId: string, update: SessionUpdate): void {
    for (const listener of this.updateListeners) {
      listener(sessionId, update);
    }
  }

  private flushBufferedDeltas(): void {
    const buffered = this.deltaBuffer;
    if (!buffered) {
      return;
    }
    this.deltaBuffer = null;
    if (buffered.timer !== null) {
      clearTimeout(buffered.timer);
    }
    if (buffered.text) {
      this.emitUpdate(buffered.sessionId, {
        sessionUpdate: "agent_message_chunk",
        content: { type: "text", text: buffered.text },
      });
    }
  }

  private enqueueDelta(sessionId: string, text: string): void {
    if (this.batchIntervalMs <= 0) {
      this.flushBufferedDeltas();
      this.emitUpdate(sessionId, {
        sessionUpdate: "agent_message_chunk",
        content: { type: "text", text },
      });
      return;
    }
    if (this.deltaBuffer && this.deltaBuffer.sessionId !== sessionId) {
      this.flushBufferedDeltas();
    }
    if (!this.deltaBuffer) {
      const timer = setTimeout(() => this.flushBufferedDeltas(), this.batchIntervalMs);
      this.deltaBuffer = { sessionId, text, timer };
      return;
    }
    this.deltaBuffer.text += text;
  }

  private handleRawMessage(rawData: unknown): void {
    if (typeof rawData !== "string") {
      return;
    }
    for (const line of rawData.split(/\r?\n/)) {
      const trimmed = line.trim();
      if (!trimmed) {
        continue;
      }
      let frame: RpcFrame;
      try {
        frame = JSON.parse(trimmed) as RpcFrame;
      } catch {
        continue;
      }
      this.dispatchFrame(frame);
    }
  }

  private dispatchFrame(frame: RpcFrame): void {
    if (!frame.method) {
      this.handleResponseFrame(frame);
      return;
    }
    if (frame.id !== undefined && frame.id !== null) {
      void this.handleServerRequest(frame.id, frame.method, frame.params ?? {});
      return;
    }
    if (frame.method === USAGE_NOTIFICATION) {
      const report = parseUsageReport(frame.params ?? {});
      if (report) {
        for (const listener of this.usageListeners) {
          listener(report);
        }
      }
      return;
    }
    if (frame.method === APPROVAL_NOTIFICATION) {
      const params = frame.params ?? {};
      if (typeof params.sessionId === "string" && typeof params.toolCallId === "string") {
        for (const listener of this.approvalListeners) {
          listener(params as unknown as ApprovalSettled);
        }
      }
      return;
    }
    if (frame.method === PRESENCE_NOTIFICATION) {
      const params = frame.params ?? {};
      if (typeof params.sessionId === "string" && Array.isArray(params.participants)) {
        for (const listener of this.presenceListeners) {
          listener(params as unknown as PresenceNotice);
        }
      }
      return;
    }
    if (frame.method === TURN_NOTIFICATION) {
      const params = frame.params ?? {};
      const state = params.state;
      if (typeof params.sessionId === "string" && (state === "started" || state === "ended")) {
        // The turn's text comes before its end, so show it first.
        this.flushBufferedDeltas();
        for (const listener of this.turnListeners) {
          listener(params as unknown as TurnNotice);
        }
      }
      return;
    }
    if (frame.method === "session/update") {
      const params = frame.params ?? {};
      const sessionId = typeof params.sessionId === "string" ? params.sessionId : "";
      const update = params.update as SessionUpdate | undefined;
      if (!sessionId || !update || typeof update.sessionUpdate !== "string") {
        return;
      }
      if (update.sessionUpdate === "agent_message_chunk") {
        // A failed run's text: Studio shows the error card from the prompt result instead.
        if ((update as { _meta?: { agentForge?: { runError?: boolean } } })._meta?.agentForge?.runError) {
          return;
        }
        const forge = (update as { _meta?: { agentForge?: { receipt?: unknown; error?: unknown } } })._meta
          ?.agentForge;
        if (forge?.receipt || forge?.error) {
          // A reopened chat's kept receipt or error card (#561): pass it on in order.
          this.flushBufferedDeltas();
          this.emitUpdate(sessionId, update);
          return;
        }
        const text = typeof update.content?.text === "string" ? update.content.text : "";
        if (text) {
          this.enqueueDelta(sessionId, text);
        }
        return;
      }
      this.flushBufferedDeltas();
      this.emitUpdate(sessionId, update);
    }
  }

  private handleResponseFrame(frame: RpcFrame): void {
    if (typeof frame.id !== "number") {
      return;
    }
    const pending = this.pendingRequests.get(frame.id);
    if (!pending) {
      return;
    }
    this.flushBufferedDeltas();
    this.pendingRequests.delete(frame.id);
    if (frame.error) {
      const msg = frame.error.message || "ACP request failed";
      pending.reject(new AcpRequestError(msg, frame.error.data));
      return;
    }
    pending.resolve(frame.result ?? {});
  }

  private async handleServerRequest(
    reqId: number | string,
    method: string,
    params: Record<string, unknown>,
  ): Promise<void> {
    if (method === "session/request_permission") {
      this.flushBufferedDeltas();
      if (typeof reqId !== "number") {
        return;
      }
      const sessionId = typeof params.sessionId === "string" ? params.sessionId : "";
      const toolCallRaw = (params.toolCall as Record<string, unknown> | undefined) ?? {};
      const optionsRaw = Array.isArray(params.options) ? (params.options as PermissionOption[]) : [];
      const approval = (params._meta as { agentForge?: { approval?: { digest?: unknown; needs?: unknown } } })
        ?.agentForge?.approval;
      if (typeof approval?.digest === "string") this.approvalDigests.set(reqId, approval.digest);
      for (const listener of this.permissionListeners) {
        listener({
          requestId: reqId,
          sessionId,
          toolCall: {
            toolCallId:
              typeof toolCallRaw.toolCallId === "string" ? toolCallRaw.toolCallId : undefined,
            title: typeof toolCallRaw.title === "string" ? toolCallRaw.title : "Tool action",
            kind: typeof toolCallRaw.kind === "string" ? toolCallRaw.kind : "other",
            status: typeof toolCallRaw.status === "string" ? toolCallRaw.status : undefined,
            rawInput: toolCallRaw.rawInput,
          },
          options: optionsRaw,
          policy: parsePolicy(params._meta),
          ...(typeof approval?.needs === "number" && approval.needs > 1
            ? { approvalsNeeded: approval.needs }
            : {}),
        });
      }
      return;
    }

    if (method === "fs/read_text_file") {
      const path = typeof params.path === "string" ? params.path : "";
      const line = typeof params.line === "number" ? params.line : null;
      const limit = typeof params.limit === "number" ? params.limit : null;
      if (!this.readFileHandler || !path) {
        this.sendFrame({
          jsonrpc: "2.0",
          id: reqId,
          error: { code: -32602, message: "Buffer not open in editor" },
        });
        return;
      }
      try {
        const content = await this.readFileHandler(path, line, limit);
        if (content === null) {
          this.sendFrame({
            jsonrpc: "2.0",
            id: reqId,
            error: { code: -32602, message: "No unsaved buffer available" },
          });
          return;
        }
        this.sendFrame({
          jsonrpc: "2.0",
          id: reqId,
          result: { content },
        });
      } catch (err) {
        this.sendFrame({
          jsonrpc: "2.0",
          id: reqId,
          error: {
            code: -32603,
            message: err instanceof Error ? err.message : "Failed to read editor buffer",
          },
        });
      }
      return;
    }

    this.sendFrame({
      jsonrpc: "2.0",
      id: reqId,
      error: { code: -32601, message: `Unsupported client request method: ${method}` },
    });
  }
}
