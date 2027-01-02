import type {
  WorkspaceSymbol,
  FolderListing,
  PreviewPort,
  ProcessLog,
  ProviderKeyResult,
  ProjectsResponse,
  ProviderKeysResponse,
  RerunResult,
  SandboxImageStatus,
  SandboxActivity,
  GitDiffResponse,
  GitStatusResponse,
  FactoryReportResponse,
  MergedChangesResponse,
  ConnectionResult,
  ConnectionsApi,
  ConnectionsResponse,
  GitHubSignInChoice,
  PullRequestText,
  ExtensionsResponse,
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
  ThreadNetwork,
  TreeEntry,
  WorkspaceChange,
  WorkspaceFile,
  WorkspaceTransport,
  StudioLayout,
  ReauthResult,
} from "../types/workspace";
import type { WebSocketConstructor, WebSocketLike } from "./acpClient";

const WATCH_RECONNECT_MS = 1000;

/** The browser session one Studio tab holds, shared by all its project clients. */
interface SharedAuth {
  csrfToken: string;
  /** The bridge refused to renew the session: nothing works until a new sign-in. */
  signedOut: boolean;
  signInListeners: Set<(signedIn: boolean) => void>;
  /**
   * The token this page connected with, in memory only (never storage), so a
   * restarted bridge with the same token takes the page back without a reload.
   */
  bearerToken: string;
  reauthing: Promise<ReauthResult> | null;
}

interface ProjectScope {
  auth: SharedAuth;
  project: string;
  /** Folder inside the project that requests work in; the project itself when absent. */
  folder?: string;
}

/** Query parameter that names the project a request works in. */
export const PROJECT_QUERY_KEY = "project";
/** Header that names the project a request works in. */
export const PROJECT_HEADER = "X-Agent-Forge-Project";

interface SessionResponse {
  csrfToken: string;
  expiresIn: number;
  workspaceRoot?: string | null;
  suggestedWorkspace?: string;
  /** Set when the sign-in is an invited person's; absent or null for the owner. */
  person?: { name: string; role: string } | null;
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
  /** Sign-in shared by the base client and every project client made from it. */
  private readonly auth: SharedAuth;
  /** The project this client works in, or "" for the base client. */
  private readonly project: string;
  /** The folder requests name instead of the project: one conversation's own folder. */
  private readonly folder: string;
  private workspaceRoot = "";
  private suggestedWorkspace = "";

  private readonly createSocket: WebSocketConstructor | undefined;

  constructor(baseUrl = "", webSocketFactory?: WebSocketConstructor, scope?: ProjectScope) {
    this.baseUrl = baseUrl.replace(/\/+$/, "");
    this.auth = scope?.auth ?? {
      csrfToken: "",
      signedOut: false,
      signInListeners: new Set(),
      bearerToken: "",
      reauthing: null,
    };
    this.project = scope?.project ?? "";
    this.folder = scope?.folder ?? this.project;
    this.workspaceRoot = this.folder;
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
    const url = this.wsUrl("/ws/workspace/watch");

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
    return this.auth.csrfToken.length > 0;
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

  /** Add this client's project to `path`, for URLs that cannot carry a header. */
  private scoped(path: string): string {
    if (!this.folder) return path;
    const sep = path.includes("?") ? "&" : "?";
    return `${path}${sep}${PROJECT_QUERY_KEY}=${encodeURIComponent(this.folder)}`;
  }

  /** A client that works in the open project `root` and shares this client's sign-in. */
  forProject(root: string): HttpWorkspaceClient {
    return new HttpWorkspaceClient(this.baseUrl, this.createSocket, { auth: this.auth, project: root });
  }

  /** {@inheritDoc WorkspaceTransport.forFolder} */
  forFolder(folder: string): HttpWorkspaceClient {
    return new HttpWorkspaceClient(this.baseUrl, this.createSocket, { auth: this.auth, project: this.project, folder });
  }

  /** The project this client works in, or "" for a client that is not tied to one. */
  getProject(): string {
    return this.project;
  }

  /** WebSocket URL of this project's terminal. */
  terminalUrl(): string {
    return this.wsUrl("/ws/terminal");
  }

  private wsUrl(path: string): string {
    if (this.baseUrl) return `${this.baseUrl.replace(/^http/, "ws")}${this.scoped(path)}`;
    const proto = typeof window !== "undefined" && window.location.protocol === "https:" ? "wss:" : "ws:";
    const host = typeof window !== "undefined" ? window.location.host : "127.0.0.1:8765";
    return `${proto}//${host}${this.scoped(path)}`;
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
    this.auth.bearerToken = trimmed;
  }

  /** {@inheritDoc WorkspaceTransport.redeemInvite} */
  async redeemInvite(inviteToken: string): Promise<void> {
    const resp = await fetch(this.url("/auth/invite"), {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: inviteToken.trim() }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    this.applySession((await resp.json()) as SessionResponse);
  }

  /** {@inheritDoc WorkspaceTransport.reauthenticate} */
  async reauthenticate(): Promise<ReauthResult> {
    const result = await this.renewSignIn();
    if (result === "ok" && this.project) {
      // A restarted bridge has no open projects: open this one again.
      await this.send(this.url("/workspace/open"), {
        method: "POST",
        credentials: "include",
        headers: this.postHeaders(),
        body: JSON.stringify({ path: this.project }),
      }).catch(() => undefined);
    }
    return result;
  }

  /** {@inheritDoc WorkspaceTransport.onSignInChange} */
  onSignInChange(listener: (signedIn: boolean) => void): () => void {
    this.auth.signInListeners.add(listener);
    return () => this.auth.signInListeners.delete(listener);
  }

  /** Every project shares one sign-in, so one attempt serves them all. */
  private renewSignIn(): Promise<ReauthResult> {
    this.auth.reauthing ??= this.signInAgain()
      .then((result) => {
        if (result === "rejected") this.setSignedOut(true);
        return result;
      })
      .finally(() => {
        this.auth.reauthing = null;
      });
    return this.auth.reauthing;
  }

  private setSignedOut(signedOut: boolean): void {
    if (signedOut) this.auth.csrfToken = ""; // Requests stop asking for a renewal.
    if (this.auth.signedOut === signedOut) return;
    this.auth.signedOut = signedOut;
    for (const listener of [...this.auth.signInListeners]) listener(!signedOut);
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
    if (resumed !== 401 && resumed !== 403) return "unreachable"; // Busy or failing, not a refusal.
    if (!this.auth.bearerToken) return "rejected";
    const signed = await attempt("/auth/session", { Authorization: `Bearer ${this.auth.bearerToken}` });
    if (signed === 0) return "unreachable";
    if (signed >= 200 && signed < 300) return "ok";
    if (signed === 401 || signed === 403) {
      this.auth.bearerToken = "";
      return "rejected";
    }
    return "unreachable";
  }

  /**
   * Reconnect with the bridge's HttpOnly session cookie; false when there is none.
   *
   * A project client reuses the tab's sign-in when it has one: resuming rotates
   * the cookie, which would strand the other projects' CSRF token.
   */
  async resumeSession(): Promise<boolean> {
    if (this.project && this.auth.csrfToken) {
      return true;
    }
    return this.rotateSession();
  }

  private async rotateSession(): Promise<boolean> {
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

  /**
   * Fetch, and recover once from an ended session or a stale CSRF token.
   *
   * A session lasts an hour, and a restarted bridge forgets it. The bridge
   * still remembers this browser, so resuming gets a new session (401).
   *
   * Another Studio tab, or a reload, rotates the session cookie. This tab's
   * cookie then belongs to the new session while its CSRF token belongs to
   * the old one, so every write fails with 403. Resuming the session with the
   * current cookie gets a matching token; the write is then sent again.
   */
  private async send(url: string, rawInit: RequestInit): Promise<Response> {
    const init = this.withProject(rawInit);
    const resp = await fetch(url, init);
    const isRead = (init.method ?? "GET").toUpperCase() === "GET";
    if (resp.status === 403 && !isRead) {
      const detail = await resp.clone().text().catch(() => "");
      if (!/csrf/i.test(detail)) return resp;
    } else if (resp.status !== 401 || !this.auth.csrfToken) {
      return resp;
    }
    if ((await this.renewSignIn()) !== "ok") {
      return resp;
    }
    const headers = new Headers(init.headers);
    if (!isRead) headers.set("X-CSRF-Token", this.auth.csrfToken);
    return fetch(url, { ...init, headers });
  }

  /** Name this client's project on a request, so the bridge serves that project. */
  private withProject(init: RequestInit): RequestInit {
    if (!this.folder) return init;
    const headers = new Headers(init.headers);
    headers.set(PROJECT_HEADER, encodeURIComponent(this.folder));
    return { ...init, headers };
  }

  private applySession(data: SessionResponse): void {
    if (!data.csrfToken) {
      throw new Error("Server response did not include a CSRF token.");
    }
    this.auth.csrfToken = data.csrfToken;
    if (!this.project) {
      this.workspaceRoot = typeof data.workspaceRoot === "string" ? data.workspaceRoot : "";
      this.suggestedWorkspace =
        typeof data.suggestedWorkspace === "string" ? data.suggestedWorkspace : "";
    }
    this.setSignedOut(false);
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
    // A project's client keeps working in its own project.
    if (!this.project) this.workspaceRoot = data.workspaceRoot;
    this.suggestedWorkspace = data.workspaceRoot;
    return data.workspaceRoot;
  }

  async openScratch(): Promise<string> {
    const resp = await this.send(this.url("/workspace/scratch"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return ((await resp.json()) as { workspaceRoot: string }).workspaceRoot;
  }

  async listProjects(): Promise<ProjectsResponse> {
    const resp = await this.send(this.url("/workspace/projects"), { method: "GET", credentials: "include" });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ProjectsResponse;
  }

  async projectShown(sessionId: string, active: boolean): Promise<void> {
    const resp = await this.send(this.url("/workspace/projects/shown"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify({ path: this.project, sessionId, active }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
  }

  async closeProject(root: string): Promise<ProjectsResponse> {
    const resp = await this.send(`${this.baseUrl}/workspace/projects/close`, {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify({ path: root }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ProjectsResponse;
  }

  async logout(): Promise<void> {
    try {
      const headers: Record<string, string> = {};
      if (this.auth.csrfToken) {
        headers["X-CSRF-Token"] = this.auth.csrfToken;
      }
      // Through send(), so an ended session still signs the remembered browser out.
      await this.send(this.url("/auth/logout"), {
        method: "POST",
        credentials: "include",
        headers,
      });
    } finally {
      this.auth.csrfToken = "";
      this.auth.bearerToken = "";
      this.workspaceRoot = this.folder;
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
    const resp = await this.send(this.url("/workspace/symbols"), { method: "GET", credentials: "include" });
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
    return `${this.baseUrl}${this.scoped(`/workspace/image?${new URLSearchParams({ path }).toString()}`)}`;
  }

  async writeFile(
    path: string,
    content: string,
  ): Promise<{ path: string; size: number; mtime_ns: number }> {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
    };
    if (this.auth.csrfToken) {
      headers["X-CSRF-Token"] = this.auth.csrfToken;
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

  async checkGitRemote(): Promise<GitStatusResponse> {
    const resp = await this.send(this.url("/workspace/git/check"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as GitStatusResponse;
  }

  async getMergedChanges(): Promise<MergedChangesResponse> {
    const resp = await this.send(this.url("/workspace/merged-changes"), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as MergedChangesResponse;
  }

  async getFactoryReport(): Promise<FactoryReportResponse> {
    const resp = await this.send(this.url("/workspace/factory-report"), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as FactoryReportResponse;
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
    if (this.auth.csrfToken) {
      headers["X-CSRF-Token"] = this.auth.csrfToken;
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

  async getSandboxImage(image: string): Promise<SandboxImageStatus> {
    const query = new URLSearchParams({ image }).toString();
    const resp = await this.send(this.url(`/settings/sandbox-image?${query}`), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as SandboxImageStatus;
  }

  async buildSandboxImage(image: string): Promise<SandboxImageStatus> {
    const resp = await this.send(this.url("/settings/sandbox-image/build"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify({ image }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as SandboxImageStatus;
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

  async listExtensions(): Promise<ExtensionsResponse> {
    const resp = await this.send(this.url("/workspace/extensions"), {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ExtensionsResponse;
  }

  /** Tokens go to the bridge in a POST body only; Studio never stores them. */
  readonly connections: ConnectionsApi = {
    list: async () => {
      const resp = await this.send(this.url("/settings/connections"), { method: "GET", credentials: "include" });
      if (!resp.ok) {
        throw new Error(await parseErrorDetail(resp));
      }
      return (await resp.json()) as ConnectionsResponse;
    },
    add: (connection) => this.postConnection("add", connection),
    signIn: (name, token = "") => this.postConnection("sign-in", { name, token }),
    finishSignIn: (name) => this.postConnection("sign-in/finish", { name }),
    cancelSignIn: (name) => this.postConnection("sign-in/cancel", { name }),
    test: (name) => this.postConnection("test", { name }),
    review: (name, seen, reads) => this.postConnection("review", { name, seen, reads }),
    remove: (name) => this.postConnection("remove", { name }),
    signOut: (name) => this.postConnection("sign-out", { name }),
  };

  private async postConnection(action: string, body: object): Promise<ConnectionResult> {
    const resp = await this.send(this.url(`/settings/connections/${action}`), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify(body),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ConnectionResult;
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

  async answerNote(suggestionId: string, keep: boolean): Promise<MemoryResponse> {
    const resp = await this.send(this.url("/workspace/memory/suggestion"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify({ suggestion_id: suggestionId, keep }),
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
    action: "message" | "message/withdraw" | "approve" | "network" | "cancel" | "integrate" | "retry" | "pull-request" | "pull-request/sign-in" | "apply" | "resolve" | "earlier-result" | "recheck",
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

  withdrawMessage(threadId: string, text: string): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "message/withdraw", { text });
  }

  approveThread(threadId: string): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "approve");
  }

  answerHostRequest(threadId: string, allow: boolean, requestId: string): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "network", { allow, request_id: requestId });
  }

  private async inboxAction(itemId: string, action: "resolve" | "fix" | "assign", body?: Record<string, unknown>): Promise<ThreadsResponse> {
    const resp = await this.send(this.url(`/workspace/super/threads/inbox/${encodeURIComponent(itemId)}/${action}`), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ThreadsResponse;
  }

  resolveInboxItem(itemId: string, decision: "approve" | "reject"): Promise<ThreadsResponse> {
    return this.inboxAction(itemId, "resolve", { decision });
  }

  assignInboxItem(itemId: string, owners: string[]): Promise<ThreadsResponse> {
    return this.inboxAction(itemId, "assign", { owners });
  }

  fixInboxItem(itemId: string): Promise<ThreadsResponse> {
    return this.inboxAction(itemId, "fix");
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

  openThreadPullRequest(threadId: string, text?: PullRequestText): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "pull-request", text && { ...text });
  }

  async getPullRequestText(threadId: string): Promise<PullRequestText> {
    const resp = await this.send(
      this.url(`/workspace/super/threads/${encodeURIComponent(threadId)}/pull-request`),
      { method: "GET", credentials: "include" },
    );
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as PullRequestText;
  }

  signInAndOpenPullRequest(threadId: string, choice: GitHubSignInChoice): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "pull-request/sign-in", choice);
  }

  applyThread(threadId: string, paths?: string[], markers?: boolean): Promise<ThreadsResponse> {
    const body = { ...(paths ? { paths } : {}), ...(markers ? { markers: true } : {}) };
    return this.threadAction(threadId, "apply", paths || markers ? body : undefined);
  }

  resolveThread(threadId: string): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "resolve");
  }

  useEarlierResult(threadId: string): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "earlier-result");
  }

  recheckThread(threadId: string): Promise<ThreadsResponse> {
    return this.threadAction(threadId, "recheck");
  }

  applyThreads(threadIds: string[], skipCheck = false): Promise<ThreadsResponse> {
    return this.threadsPost("apply-batch", { thread_ids: threadIds, skip_check: skipCheck });
  }

  undoApplyThreads(): Promise<ThreadsResponse> {
    return this.threadsPost("undo-batch");
  }

  private async threadsPost(path: string, body?: Record<string, unknown>): Promise<ThreadsResponse> {
    const resp = await this.send(this.url(`/workspace/super/threads/${path}`), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      ...(body ? { body: JSON.stringify(body) } : {}),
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

  async setSwarmsEnabled(enabled: boolean): Promise<SwarmsResponse> {
    const resp = await this.send(this.url("/workspace/super/swarms/settings"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify({ enabled }),
    });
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

  async updateThreadSettings(settings: {
    verifyCommand: string | null;
    onReady?: OnReady;
    network?: ThreadNetwork;
  }): Promise<ThreadsResponse> {
    const resp = await this.send(this.url("/workspace/super/threads/settings"), {
      method: "POST",
      credentials: "include",
      headers: this.postHeaders(),
      body: JSON.stringify({
        verify_command: settings.verifyCommand,
        on_ready: settings.onReady,
        network: settings.network,
      }),
    });
    if (!resp.ok) {
      throw new Error(await parseErrorDetail(resp));
    }
    return (await resp.json()) as ThreadsResponse;
  }
}
