import { afterEach, describe, expect, it, vi } from "vitest";
import type { ToolCallEntry } from "../components/ToolCallCard";
import { HttpWorkspaceClient } from "../services/workspaceClient";
import { settleUnfinishedSteps, UNFINISHED_STEP_NOTE } from "../utils/settleTurn";

const ok = (body: object) =>
  new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

describe("signing in again after the bridge drops (#464)", () => {
  const originalFetch = globalThis.fetch;
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  async function connected(responses: Array<(url: string, init?: RequestInit) => Response | Promise<Response>>) {
    const calls: Array<{ url: string; auth: string }> = [];
    let next = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const headers = (init?.headers ?? {}) as Record<string, string>;
      calls.push({ url, auth: headers.Authorization ?? "" });
      if (calls.length === 1) return ok({ csrfToken: "c1" });
      const respond = responses[next++];
      return respond(url, init);
    }) as typeof fetch;
    const client = new HttpWorkspaceClient("");
    await client.connectWithToken("tok");
    return { client, calls };
  }

  it("uses the session cookie when the bridge still knows it", async () => {
    const { client, calls } = await connected([() => ok({ csrfToken: "c2" })]);
    await expect(client.reauthenticate()).resolves.toBe("ok");
    expect(calls.map((c) => c.url)).toEqual(["/auth/session", "/auth/session/resume"]);
  });

  it("signs in with the remembered token after a restart with the same token", async () => {
    const { client, calls } = await connected([
      () => new Response("", { status: 401 }),
      () => ok({ csrfToken: "c3" }),
    ]);
    await expect(client.reauthenticate()).resolves.toBe("ok");
    expect(calls[2]).toEqual({ url: "/auth/session", auth: "Bearer tok" });
  });

  it("reports a restart with another token, then forgets the old token", async () => {
    const { client } = await connected([
      () => new Response("", { status: 401 }),
      () => new Response("", { status: 401 }),
      () => new Response("", { status: 401 }),
    ]);
    await expect(client.reauthenticate()).resolves.toBe("rejected");
    await expect(client.reauthenticate()).resolves.toBe("rejected");
  });

  it("keeps waiting while the bridge does not answer", async () => {
    const { client } = await connected([
      () => {
        throw new TypeError("Failed to fetch");
      },
    ]);
    await expect(client.reauthenticate()).resolves.toBe("unreachable");
  });

  it("renews an ended session once and repeats the request", async () => {
    const { client, calls } = await connected([
      () => new Response("", { status: 401 }),
      () => ok({ csrfToken: "c2" }),
      () => ok({ projects: [], recent: [] }),
    ]);
    await expect(client.listProjects()).resolves.toMatchObject({ projects: [] });
    expect(calls.slice(1).map((c) => c.url)).toEqual([
      "/workspace/projects",
      "/auth/session/resume",
      "/workspace/projects",
    ]);
  });

  it("asks only once when the bridge no longer knows the browser", async () => {
    const unauthorized = () => new Response("", { status: 401 });
    const { client, calls } = await connected([
      unauthorized, // the request
      unauthorized, // the remembered browser
      unauthorized, // the token this page connected with
      unauthorized, // the next request
      () => ok({ csrfToken: "c9" }),
    ]);
    const changes: boolean[] = [];
    client.onSignInChange((signedIn) => changes.push(signedIn));
    await expect(client.listProjects()).rejects.toThrow();
    await expect(client.listProjects()).rejects.toThrow();
    expect(calls.filter((c) => c.url === "/auth/session/resume")).toHaveLength(1);
    expect(changes).toEqual([false]);
    // Another tab signed this browser in: trying again brings the page back.
    await expect(client.reauthenticate()).resolves.toBe("ok");
    expect(changes).toEqual([false, true]);
  });

  it("does not call a busy bridge a sign-out", async () => {
    const { client } = await connected([
      () => new Response("", { status: 401 }),
      () => new Response("", { status: 429 }),
    ]);
    const changes: boolean[] = [];
    client.onSignInChange((signedIn) => changes.push(signedIn));
    await expect(client.listProjects()).rejects.toThrow();
    expect(changes).toEqual([]);
  });

  it("signs the remembered browser out even when its session has ended", async () => {
    const { client, calls } = await connected([
      () => new Response("", { status: 401 }),
      () => ok({ csrfToken: "c2" }),
      (_url, init) => {
        expect(new Headers(init?.headers).get("X-CSRF-Token")).toBe("c2");
        return ok({ status: "logged_out" });
      },
    ]);
    await client.logout();
    expect(calls.map((c) => c.url).slice(-1)).toEqual(["/auth/logout"]);
    expect(calls).toHaveLength(4);
  });

  it("never stores the token", async () => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    await connected([]);
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });
});

describe("settleUnfinishedSteps", () => {
  const tool = (status: ToolCallEntry["status"], liveOutput?: string): ToolCallEntry => ({
    kind: "tool",
    id: "t",
    toolCallId: "c",
    title: "shell",
    toolKind: "execute",
    status,
    content: [],
    locations: [],
    ...(liveOutput ? { liveOutput } : {}),
  });

  it("marks running steps failed with a note and keeps their output", () => {
    const [settled] = settleUnfinishedSteps([tool("in_progress", "half way\n")]);
    expect(settled.status).toBe("failed");
    const block = settled.content[0];
    expect(block.type === "content" && block.content.text).toBe(`half way\n\n${UNFINISHED_STEP_NOTE}`);
  });

  it("returns the same array when nothing was running", () => {
    const items = [tool("completed"), { kind: "assistant", id: "a", text: "hi" }];
    expect(settleUnfinishedSteps(items)).toBe(items);
  });
});
