import type {
  WorkspaceSymbol,
  FolderListing,
  PreviewPort,
  ProcessLog,
  ProviderKeyResult,
  ProviderKeysResponse,
  RerunResult,
  SandboxActivity,
  GitDiffResponse,
  GitStatusResponse,
  MemoryResponse,
  SuperAdmissionMode,
  SuperDispatchOptions,
  SuperStateResponse,
  SuperTicketDiffResponse,
  SuperThreadDetail,
  SwarmDetailResponse,
  SwarmsResponse,
  ThreadsResponse,
  OnReady,
  TreeEntry,
  WorkspaceChange,
  WorkspaceFile,
  WorkspaceTransport,
  StudioLayout,
  ReauthResult,
} from "../types/workspace";
import type { WebSocketConstructor, WebSocketLike } from "./acpClient";

const WATCH_RECONNECT_MS = 1000;

interface SessionResponse {
  csrfToken: string;
  expiresIn: number;
  workspaceRoot?: string | null;
  suggestedWorkspace?: string;
}

async function parseErrorDetail(resp: Response): Promise<string> {
  try {
    const body = (await resp.json()) as { detail?: unknown };
    if (typeof body.detail === "string" && body.detail.trim()) {
      return body.detail;
    }
  } catch {
    // Fall back to HTTP status text when error body is not JSON
  }
  return `Request failed (${resp.status} ${resp.statusText || "error"})`;
}

/**
 * HTTP + Cookie/CSRF workspace companion client matching `agent_forge/acp/ws_transport.py`.
 * Never persists credentials in browser storage APIs or sends tokens in URL queries.
 */
export class HttpWorkspaceClient implements WorkspaceTransport {
  private readonly baseUrl: string;
  private csrfToken = "";
  /**
   * The token this page connected with, in memory only (never storage), so a
   * restarted bridge with the same token takes the page back without a reload.
   */
  private bearerToken = "";
  private reauthing: Promise<ReauthResult> | null = null;
  private workspaceRoot = "";
  private suggestedWorkspace = "";

  private readonly createSocket: WebSocketConstructor | undefined;

  constructor(baseUrl = "", webSocketFactory?: WebSocketConstructor) {
    this.baseUrl = baseUrl.replace(/\/+$/, "");
    this.createSocket =
      webSocketFactory ?? (globalThis.WebSocket as unknown as WebSocketConstructor | undefined);
  }

  /**
   * Follow `/ws/workspace/watch` (authenticated by the session cookie) and reconnect
   * after drops until the returned function is called.
   */
  watchWorkspace(onChange: (change: WorkspaceChange) => void): () => void {
    const createSocket = this.createSocket;
    if (!createSocket || typeof window === "undefined") {
      return () => {};
    }
    let stopped = false;
    let socket: WebSocketLike | null = null;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = this.baseUrl
      ? `${this.baseUrl.replace(/^http/, "ws")}/ws/workspace/watch`
      : `${proto}//${window.location.host}/ws/workspace/watch`;

    const open = (): void => {
      if (stopped) {
        return;
      }
      socket = new createSocket(url);
      socket.addEventListener("message", (ev) => {
        try {
          const data = JSON.parse(String(ev.data)) as Partial<WorkspaceChange> & { type?: string };
          if (data.type === "workspace.changed") {
            onChange({
              added: data.added ?? [],
              modified: data.modified ?? [],
              deleted: data.deleted ?? [],
            });
          }
        } catch {
          // Ignore frames that are not JSON change events.
        }
      });
      socket.addEventListener("close", () => {
        socket = null;
        if (!stopped) {
          retry = setTimeout(open, WATCH_RECONNECT_MS);
        }
      });
    };
    open();
    return () => {
      stopped = true;
      if (retry !== undefined) {
        clearTimeout(retry);
      }
      socket?.close();
    };
  }

  hasActiveCsrfToken(): boolean {
    return this.csrfToken.length > 0;
  }

  getWorkspaceRoot(): string {
    return this.workspaceRoot;
  }

  getSuggestedWorkspace(): string {
    return this.suggestedWorkspace || this.workspaceRoot;
  }

  private url(path: string): string {
    return `${this.baseUrl}${path}`;
  }

  async connectWithToken(bearerToken: string): Promise<void> {
    const trimmed = bearerToken.trim();
    if (!trimmed) {
      throw new Error("Bearer token is required to connect.");
    }
    const resp = await fetch(this.url("/auth/session"), {
      method: "POST",
      credentials: "include",
      headers: {
        Authorization: `Bearer ${trimmed}`,
      },
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    this.applySession((await resp.json()) as SessionResponse);
    this.bearerToken = trimmed;
  }

  /** {@inheritDoc WorkspaceTransport.reauthenticate} */
  reauthenticate(): Promise<ReauthResult> {
    this.reauthing ??= this.signInAgain().finally(() => {
      this.reauthing = null;
    });
    return this.reauthing;
  }

  private async signInAgain(): Promise<ReauthResult> {
    const attempt = async (path: string, headers: Record<string, string>): Promise<number> => {
      try {
        const resp = await fetch(this.url(path), { method: "POST", credentials: "include", headers });
        if (resp.ok) this.applySession((await resp.json()) as SessionResponse);
        return resp.status;
      } catch {
        return 0; // The bridge is not answering yet.
      }
    };
    const resumed = await attempt("/auth/session/resume", {});
    if (resumed === 0) return "unreachable";
    if (resumed >= 200 && resumed < 300) return "ok";
    if (!this.bearerToken) return "rejected";
    const signed = await attempt("/auth/session", { Authorization: `Bearer ${this.bearerToken}` });
    if (signed === 0) return "unreachable";
    if (signed >= 200 && signed < 300) return "ok";
    if (signed === 401 || signed === 403) {
      this.bearerToken = "";
      return "rejected";
    }
    return "unreachable";
  }

  /** Reconnect with the bridge's HttpOnly session cookie; false when there is none. */
  async resumeSession(): Promise<boolean> {
    const resp = await fetch(this.url("/auth/session/resume"), {
      method: "POST",
      credentials: "include",
    });
    if (resp.status === 401) {
      return false;
    }
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    this.applySession((await resp.json()) as SessionResponse);
    return true;
  }

  private resuming: Promise<boolean> | null = null;

  /**
   * Fetch, and recover once from a stale CSRF token.
   *
   * Another Studio tab, or a reload, rotates the session cookie. This tab's
   * cookie then belongs to the new session while its CSRF token belongs to
   * the old one, so every write fails with 403. Resuming the session with the
   * current cookie gets a matching token; the write is then sent again.
   */
  private async send(url: string, init: RequestInit): Promise<Response> {
    const resp = await fetch(url, init);
    if (resp.status !== 403 || (init.method ?? "GET").toUpperCase() === "GET") {
      return resp;
    }
    const detail = await resp.clone().text().catch(() => "");
    if (!/csrf/i.test(detail)) {
      return resp;
    }
    this.resuming ??= this.resumeSession().finally(() => {
      this.resuming = null;
    });
    const resumed = await this.resuming.catch(() => false);
    if (!resumed) {
      return resp;
    }
    const headers = new Headers(init.headers);
    headers.set("X-CSRF-Token", this.csrfToken);
    return fetch(url, { ...init, headers });
  }

  private applySession(data: SessionResponse): void {
    if (!data.csrfToken) {
      throw new Error("Server response did not include a CSRF token.");
    }
    this.csrfToken = data.csrfToken;
    this.workspaceRoot = typeof data.workspaceRoot === "string" ? data.workspaceRoot : "";
    this.suggestedWorkspace =
      typeof data.suggestedWorkspace === "string" ? data.suggestedWorkspace : "";
  }

  async browseFolders(path = ""): Promise<FolderListing> {
    const params = new URLSearchParams();
    if (path) {
      params.set("path", path);
    }
    const query = params.toString();
    const resp = await this.send(this.url(`/workspace/browse${query ? `?${query}` : ""}`), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as FolderListing;
  }

  async openWorkspace(path: string, create = false): Promise<string> {
    const resp = await this.send(this.url("/workspace/open"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify({ path, create }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    const data = (await resp.json()) as { workspaceRoot: string };
    this.workspaceRoot = data.workspaceRoot;
    this.suggestedWorkspace = data.workspaceRoot;
    return data.workspaceRoot;
  }

  async logout(): Promise<void> {
    try {
      const headers: Record<string, string> = {};
      if (this.csrfToken) {
        headers["X-CSRF-Token"] = this.csrfToken;
      }
      await fetch(this.url("/auth/logout"), {
        method: "POST",
        credentials: "include",
        headers,
      });
    } finally {
      this.csrfToken = "";
      this.bearerToken = "";
      this.workspaceRoot = "";
      this.suggestedWorkspace = "";
    }
  }

  async listTree(path = "", maxDepth = 6): Promise<TreeEntry[]> {
    const params = new URLSearchParams();
    if (path) {
      params.set("path", path);
    }
    params.set("max_depth", String(maxDepth));
    const resp = await this.send(this.url(`/workspace/tree?${params.toString()}`), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    const data = (await resp.json()) as { entries: TreeEntry[] };
    return data.entries;
  }

  async listSymbols(): Promise<{ symbols: WorkspaceSymbol[]; truncated: boolean }> {
    const resp = await fetch(this.url("/workspace/symbols"), { method: "GET", credentials: "include" });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as { symbols: WorkspaceSymbol[]; truncated: boolean };
  }

  async readFile(path: string): Promise<WorkspaceFile> {
    const params = new URLSearchParams({ path });
    const resp = await this.send(this.url(`/workspace/file?${params.toString()}`), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as WorkspaceFile;
  }

  imageUrl(path: string): string {
    return this.url(`/workspace/image?${new URLSearchParams({ path }).toString()}`);
  }

  async writeFile(
    path: string,
    content: string,
  ): Promise<{ path: string; size: number; mtime_ns: number }> {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
    };
    if (this.csrfToken) {
      headers["X-CSRF-Token"] = this.csrfToken;
    }
    const resp = await this.send(this.url("/workspace/file"), {
      method: "POST",
      credentials: "include",
      headers,
      body: JSON.stringify({ path, content }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as { path: string; size: number; mtime_ns: number };
  }

  async getGitStatus(): Promise<GitStatusResponse> {
    const resp = await this.send(this.url("/workspace/git/status"), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as GitStatusResponse;
  }

  async getGitDiff(path?: string, staged = false): Promise<GitDiffResponse> {
    const params = new URLSearchParams({ staged: String(staged) });
    if (path) {
      params.set("path", path);
    }
    const resp = await this.send(this.url(`/workspace/git/diff?${params.toString()}`), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as GitDiffResponse;
  }

  private postHeaders(): Record<string, string> {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
    };
    if (this.csrfToken) {
      headers["X-CSRF-Token"] = this.csrfToken;
    }
    return headers;
  }

  async listPreviewPorts(): Promise<PreviewPort[]> {
    const resp = await this.send(this.url("/preview/ports"), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    const data = (await resp.json()) as { ports?: PreviewPort[] };
    return data.ports ?? [];
  }

  async listSandboxActivity(): Promise<SandboxActivity> {
    const resp = await this.send(this.url("/preview/ports"), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    const data = (await resp.json()) as Partial<SandboxActivity>;
    return { ports: data.ports ?? [], processes: data.processes ?? [] };
  }

  async readProcessLog(sessionId: string, processId: string): Promise<ProcessLog> {
    const path = `/preview/processes/${encodeURIComponent(sessionId)}/${encodeURIComponent(processId)}/log`;
    const resp = await this.send(this.url(path), { method: "GET", credentials: "include" });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ProcessLog;
  }

  async stopProcess(sessionId: string, processId: string): Promise<void> {
    const path = `/preview/processes/${encodeURIComponent(sessionId)}/${encodeURIComponent(processId)}/stop`;
    const resp = await this.send(this.url(path), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
  }

  async rerunCommand(sessionId: string, command: string): Promise<RerunResult> {
    const resp = await this.send(this.url("/preview/rerun"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify({ sessionId, command }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as RerunResult;
  }

  async stopPreviewPort(port: number, sessionId?: string): Promise<void> {
    const resp = await this.send(this.url("/preview/stop-port"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify(sessionId ? { port, sessionId } : { port }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
  }

  async forwardPreviewPort(port: number, sessionId?: string): Promise<string> {
    const resp = await this.send(this.url("/preview/forward"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify(sessionId ? { port, sessionId } : { port }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return ((await resp.json()) as { url: string }).url;
  }

  async listProviderKeys(): Promise<ProviderKeysResponse> {
    const resp = await this.send(this.url("/settings/provider-keys"), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ProviderKeysResponse;
  }

  /** The key goes to the bridge in a POST body only; Studio never stores it. */
  async saveProviderKey(provider: string, key: string, verify = true): Promise<ProviderKeyResult> {
    return this.postProviderKey("/settings/provider-keys/save", { provider, key, verify });
  }

  async testProviderKey(provider: string): Promise<ProviderKeyResult> {
    return this.postProviderKey("/settings/provider-keys/test", { provider });
  }

  async removeProviderKey(provider: string): Promise<ProviderKeyResult> {
    const data = await this.postProviderKey("/settings/provider-keys/remove", { provider });
    return { status: data.status, check: null };
  }

  async getLayout(): Promise<StudioLayout | null> {
    const resp = await this.send(this.url("/settings/layout"), { method: "GET", credentials: "include" });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return ((await resp.json()) as { layout: StudioLayout | null }).layout;
  }

  async saveLayout(layout: StudioLayout): Promise<void> {
    const resp = await this.send(this.url("/settings/layout"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify(layout),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
  }

  private async postProviderKey(path: string, body: object): Promise<ProviderKeyResult> {
    const resp = await this.send(this.url(path), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify(body),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ProviderKeyResult;
  }

  async listMemory(): Promise<MemoryResponse> {
    const resp = await this.send(this.url("/workspace/memory"), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as MemoryResponse;
  }

  async addMemory(text: string, category = "general"): Promise<MemoryResponse> {
    const resp = await this.send(this.url("/workspace/memory/add"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify({ text, category }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as MemoryResponse;
  }

  async removeMemory(entryId: string): Promise<MemoryResponse> {
    const resp = await this.send(this.url("/workspace/memory/remove"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify({ entry_id: entryId }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as MemoryResponse;
  }

  async clearMemory(): Promise<MemoryResponse> {
    const resp = await this.send(this.url("/workspace/memory/clear"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as MemoryResponse;
  }

  async getSuperState(): Promise<SuperStateResponse> {
    const resp = await this.send(this.url("/workspace/super/state"), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as SuperStateResponse;
  }

  async routeSuperInput(
    rawText: string,
    admissionMode?: SuperAdmissionMode,
    allowQuestion = false,
  ): Promise<SuperStateResponse> {
    const body: Record<string, string | boolean> = { raw_text: rawText };
    if (admissionMode) {
      body.admission_mode = admissionMode;
    }
    if (allowQuestion) {
      body.allow_question = true;
    }
    const resp = await this.send(this.url("/workspace/super/route"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify(body),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as SuperStateResponse;
  }

  async dispatchSuperTickets(options: SuperDispatchOptions = {}): Promise<SuperStateResponse> {
    const body: Record<string, string> = {};
    if (options.provider) {
      body.provider = options.provider;
    }
    if (options.model) {
      body.model = options.model;
    }
    if (options.verifyCommand?.trim()) {
      body.verify_command = options.verifyCommand.trim();
    }
    const resp = await this.send(this.url("/workspace/super/dispatch"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify(body),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as SuperStateResponse;
  }

  async cancelSuperTicket(ticketId: string): Promise<SuperStateResponse> {
    const resp = await this.send(
      this.url(`/workspace/super/ticket/${encodeURIComponent(ticketId)}/cancel`),
      {
        method: "POST",
        credentials: "include",
        headers: this.postHeaders(),
      },
    );
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as SuperStateResponse;
  }

  async resolveSuperInbox(
    itemId: string,
    decision: "approve" | "reject",
    note = "",
  ): Promise<SuperStateResponse> {
    const resp = await this.send(this.url("/workspace/super/inbox/resolve"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify({ item_id: itemId, decision, note }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as SuperStateResponse;
  }

  async integrateSuperReady(
    strategy: "merge" | "rebase" = "merge",
    ticketIds?: string[],
  ): Promise<SuperStateResponse> {
    const resp = await this.send(this.url("/workspace/super/integrate"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify(ticketIds ? { strategy, ticket_ids: ticketIds } : { strategy }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as SuperStateResponse;
  }

  async getSuperTicketDiff(ticketId: string): Promise<SuperTicketDiffResponse> {
    const resp = await this.send(
      this.url(`/workspace/super/ticket/${encodeURIComponent(ticketId)}/diff`),
      {
        method: "GET",
        credentials: "include",
      },
    );
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as SuperTicketDiffResponse;
  }

  async listThreads(): Promise<ThreadsResponse> {
    const resp = await this.send(this.url("/workspace/super/threads"), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ThreadsResponse;
  }

  async getThread(threadId: string): Promise<SuperThreadDetail> {
    const resp = await this.send(
      this.url(`/workspace/super/threads/${encodeURIComponent(threadId)}`),
      { method: "GET", credentials: "include" },
    );
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as SuperThreadDetail;
  }

  private async threadAction(
    threadId: string,
    action: "message" | "approve" | "cancel" | "integrate" | "retry" | "pull-request" | "apply" | "resolve",
    body?: Record<string, unknown>,
  ): Promise<ThreadsResponse> {
    const resp = await this.send(
      this.url(`/workspace/super/threads/${encodeURIComponent(threadId)}/${action}`),
      {
        method: "POST",
        credentials: "include",
        headers: this.postHeaders(),
        body: body ? JSON.stringify(body) : undefined,
      },
    );
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ThreadsResponse;
  }

  messageThread(threadId: string, text: string): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "message", { text });
  }

  approveThread(threadId: string): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "approve");
  }

  cancelThread(threadId: string): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "cancel");
  }

  retryThread(threadId: string, options: { model?: string; fresh?: boolean } = {}): Promise<ThreadsResponse> {
    const body: Record<string, unknown> = {};
    if (options.model) body.model = options.model;
    if (options.fresh) body.fresh = true;
    return this.threadAction(threadId, "retry", Object.keys(body).length > 0 ? body : undefined);
  }

  integrateThread(threadId: string): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "integrate");
  }

  openThreadPullRequest(threadId: string): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "pull-request");
  }

  applyThread(threadId: string, paths?: string[], markers?: boolean): Promise<ThreadsResponse> {
    const body = { ...(paths ? { paths } : {}), ...(markers ? { markers: true } : {}) };
    return this.threadAction(threadId, "apply", paths || markers ? body : undefined);
  }

  resolveThread(threadId: string): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "resolve");
  }

  private async threadsPost(path: string): Promise<ThreadsResponse> {
    const resp = await this.send(this.url(`/workspace/super/threads/${path}`), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ThreadsResponse;
  }

  refreshThreadPullRequests(): Promise<ThreadsResponse> {
    return this.threadsPost("refresh-pull-requests");
  }

  pullBranch(): Promise<ThreadsResponse> {
    return this.threadsPost("pull");
  }

  async makeGitRepository(): Promise<ThreadsResponse> {
    const resp = await this.send(this.url("/workspace/super/folder/make-git"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ThreadsResponse;
  }

  async listSwarms(): Promise<SwarmsResponse> {
    const resp = await this.send(this.url("/workspace/super/swarms"), { method: "GET", credentials: "include" });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as SwarmsResponse;
  }

  async getSwarm(swarmId: string): Promise<SwarmDetailResponse> {
    const resp = await this.send(this.url(`/workspace/super/swarms/${encodeURIComponent(swarmId)}`), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as SwarmDetailResponse;
  }

  private async swarmAction(
    swarmId: string,
    action: "select" | "integrate" | "cancel",
    body?: Record<string, unknown>,
  ): Promise<SwarmDetailResponse> {
    const resp = await this.send(this.url(`/workspace/super/swarms/${encodeURIComponent(swarmId)}/${action}`), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as SwarmDetailResponse;
  }

  selectSwarmMember(swarmId: string, threadId: string): Promise<SwarmDetailResponse> {
    return this.swarmAction(swarmId, "select", { thread_id: threadId });
  }

  integrateSwarm(swarmId: string): Promise<SwarmDetailResponse> {
    return this.swarmAction(swarmId, "integrate");
  }

  cancelSwarm(swarmId: string): Promise<SwarmDetailResponse> {
    return this.swarmAction(swarmId, "cancel");
  }

  async updateThreadSettings(settings: { verifyCommand: string | null; onReady?: OnReady }): Promise<ThreadsResponse> {
    const resp = await this.send(this.url("/workspace/super/threads/settings"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify({ verify_command: settings.verifyCommand, on_ready: settings.onReady }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ThreadsResponse;
  }
}
