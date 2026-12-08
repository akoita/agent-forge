import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HttpWorkspaceClient } from "../services/workspaceClient";

describe("HttpWorkspaceClient security and transport contract", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("project clients name their project and share one sign-in", async () => {
    const seen: { url: string; project: string | null; csrf: string | null }[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const headers = new Headers(init?.headers);
      seen.push({ url, project: headers.get("X-Agent-Forge-Project"), csrf: headers.get("X-CSRF-Token") });
      if (url === "/auth/session") {
        return new Response(JSON.stringify({ csrfToken: "csrf-1", workspaceRoot: "/w/b" }), { status: 200 });
      }
      if (url.startsWith("/workspace/tree")) return new Response(JSON.stringify({ entries: [] }), { status: 200 });
      if (url === "/workspace/file") return new Response(JSON.stringify({ path: "x", size: 1, mtime_ns: 1 }), { status: 200 });
      throw new Error(`Unexpected fetch URL: ${url}`);
    });
    globalThis.fetch = fetchMock as typeof fetch;

    const base = new HttpWorkspaceClient();
    await base.connectWithToken("t");
    const alpha = base.forProject("/w/ä lpha");
    // Resuming reuses the tab's sign-in instead of rotating the cookie.
    expect(await alpha.resumeSession()).toBe(true);
    expect(alpha.getWorkspaceRoot()).toBe("/w/ä lpha");
    await alpha.listTree();
    await alpha.writeFile("x", "1");
    expect(seen.map((r) => r.url)).not.toContain("/auth/session/resume");
    const writes = seen.filter((r) => r.url === "/workspace/file");
    expect(writes[0]).toEqual({ url: "/workspace/file", project: encodeURIComponent("/w/ä lpha"), csrf: "csrf-1" });
    expect(seen.find((r) => r.url.startsWith("/workspace/tree"))?.project).toBe(encodeURIComponent("/w/ä lpha"));
    // URLs that cannot carry a header name the project in the query.
    expect(alpha.imageUrl("a.png")).toBe(`/workspace/image?path=a.png&project=${encodeURIComponent("/w/ä lpha")}`);
    expect(alpha.terminalUrl()).toMatch(/\/ws\/terminal\?project=%2Fw%2F%C3%A4%20lpha$/);
    expect(base.getWorkspaceRoot()).toBe("/w/b");

    // After a bridge restart, signing in again reopens the project.
    seen.length = 0;
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      seen.push({ url, project: new Headers(init?.headers).get("X-Agent-Forge-Project"), csrf: null });
      if (url === "/auth/session/resume") return new Response(JSON.stringify({ csrfToken: "csrf-2" }), { status: 200 });
      if (url === "/workspace/open") return new Response(JSON.stringify({ workspaceRoot: "/w/ä lpha" }), { status: 200 });
      throw new Error(`Unexpected fetch URL: ${url}`);
    });
    expect(await alpha.reauthenticate()).toBe("ok");
    expect(seen.map((r) => r.url)).toEqual(["/auth/session/resume", "/workspace/open"]);
    expect(JSON.parse(String(fetchMock.mock.calls.at(-1)?.[1]?.body))).toEqual({ path: "/w/ä lpha" });
  });

  it("exchanges Bearer token via header and keeps CSRF strictly in memory", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/auth/session") {
        expect(init?.method).toBe("POST");
        expect(init?.credentials).toBe("include");
        expect(init?.headers).toEqual({ Authorization: "Bearer super-secret" });
        return new Response(JSON.stringify({ csrfToken: "csrf-123", expiresIn: 3600 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "/workspace/file" && init?.method === "POST") {
        expect(init?.credentials).toBe("include");
        expect(init?.headers).toEqual({
          "Content-Type": "application/json",
          "X-CSRF-Token": "csrf-123",
        });
        return new Response(JSON.stringify({ path: "app.py", size: 5, mtime_ns: 10 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "/auth/logout") {
        expect(init?.headers).toEqual({ "X-CSRF-Token": "csrf-123" });
        return new Response(JSON.stringify({ status: "logged_out" }), { status: 200 });
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    });
    globalThis.fetch = fetchMock as typeof fetch;

    const client = new HttpWorkspaceClient();
    await client.connectWithToken("super-secret");

    expect(client.hasActiveCsrfToken()).toBe(true);
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
    for (const [calledUrl] of fetchMock.mock.calls) {
      expect(String(calledUrl)).not.toContain("super-secret");
      expect(String(calledUrl)).not.toContain("token=");
    }

    await client.writeFile("app.py", "x = 1");
    await client.logout();
    expect(client.hasActiveCsrfToken()).toBe(false);
  });
});

describe("HttpWorkspaceClient.watchWorkspace", () => {
  class FakeWatchSocket {
    static instances: FakeWatchSocket[] = [];
    readyState = 1;
    closed = false;
    private listeners: Record<string, ((ev: { data?: unknown }) => void)[]> = {};
    constructor(public url: string) {
      FakeWatchSocket.instances.push(this);
    }
    send(): void {}
    close(): void {
      this.closed = true;
    }
    addEventListener(type: string, cb: (ev: { data?: unknown }) => void): void {
      (this.listeners[type] ??= []).push(cb);
    }
    emit(type: string, ev: { data?: unknown } = {}): void {
      for (const cb of this.listeners[type] ?? []) cb(ev);
    }
  }

  it("parses change events, reconnects after a drop, and stops cleanly", () => {
    vi.useFakeTimers();
    FakeWatchSocket.instances = [];
    const client = new HttpWorkspaceClient(
      "",
      FakeWatchSocket as unknown as new (url: string) => never,
    );
    const changes: unknown[] = [];
    const stop = client.watchWorkspace((change) => changes.push(change));

    const first = FakeWatchSocket.instances[0];
    expect(first.url).toMatch(/^ws:\/\/.+\/ws\/workspace\/watch$/);
    first.emit("message", { data: JSON.stringify({ type: "workspace.changed", modified: ["a.py"] }) });
    first.emit("message", { data: "not json" });
    expect(changes).toEqual([{ added: [], modified: ["a.py"], deleted: [] }]);

    first.emit("close");
    vi.advanceTimersByTime(1000);
    expect(FakeWatchSocket.instances).toHaveLength(2);

    stop();
    expect(FakeWatchSocket.instances[1].closed).toBe(true);
    FakeWatchSocket.instances[1].emit("close");
    vi.advanceTimersByTime(5000);
    expect(FakeWatchSocket.instances).toHaveLength(2);
    vi.useRealTimers();
  });

  it("recovers once from a CSRF token another tab made stale, then retries the write", async () => {
    let sent = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/auth/session") {
        return new Response(JSON.stringify({ csrfToken: "old", expiresIn: 3600 }), { status: 200 });
      }
      if (url === "/auth/session/resume") {
        return new Response(JSON.stringify({ csrfToken: "fresh", expiresIn: 3600 }), { status: 200 });
      }
      if (url === "/workspace/super/threads/tkt-1/approve") {
        sent += 1;
        const token = new Headers(init?.headers).get("X-CSRF-Token");
        if (token !== "fresh") {
          return new Response(JSON.stringify({ detail: "Invalid or missing CSRF token" }), { status: 403 });
        }
        return new Response(JSON.stringify({ threads: [], counts: {}, settings: {} }), { status: 200 });
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    });
    globalThis.fetch = fetchMock as typeof fetch;

    const client = new HttpWorkspaceClient();
    await client.connectWithToken("t");
    await client.approveThread!("tkt-1");
    expect(sent).toBe(2);
    expect(fetchMock.mock.calls.filter(([u]) => String(u) === "/auth/session/resume")).toHaveLength(1);
  });

  it("does not retry a 403 that is not about the CSRF token", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/auth/session") {
        return new Response(JSON.stringify({ csrfToken: "a", expiresIn: 3600 }), { status: 200 });
      }
      return new Response(JSON.stringify({ detail: "Path is outside the workspace" }), { status: 403 });
    });
    globalThis.fetch = fetchMock as typeof fetch;
    const client = new HttpWorkspaceClient();
    await client.connectWithToken("t");
    await expect(client.writeFile("../x", "y")).rejects.toThrow(/outside the workspace/);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
