import { expect, type Page } from "@playwright/test";

const SUPER_SUMMARY = {
  total: 0,
  admitted: 0,
  dispatched: 0,
  ready_for_review: 0,
  integrated: 0,
  blocked: 0,
  failed: 0,
  unresolved_inbox: 0,
};

export interface AcpRequest {
  id?: number;
  method?: string;
  params?: Record<string, unknown>;
}

/** Sends a notification from the bridge, such as a `session/update`. */
export type AcpNotify = (method: string, params: unknown) => void;

/** Answers an ACP request a test cares about; returns false to fall through. */
export type AcpHandler = (msg: AcpRequest, reply: (result: unknown) => void, notify: AcpNotify) => boolean;

/** A bridge that remembers the layout it is sent, like the real one. */
export async function mockBridge(page: Page, saved: { layout: unknown }, acp?: AcpHandler): Promise<void> {
  await page.route("**/auth/session", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ csrfToken: "e2e-csrf", expiresIn: 3600, workspaceRoot: "/tmp/e2e-repo" }),
    }),
  );
  await page.route("**/workspace/tree**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ entries: [{ path: "main.py", name: "main.py", kind: "file", size: 1, mtime_ns: 1 }] }),
    }),
  );
  await page.route("**/workspace/git/status", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ branch: "main", entries: [] }) }),
  );
  await page.route("**/workspace/memory", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ path: ".agent-forge/memory.md", entries: [], raw: "" }),
    }),
  );
  await page.route("**/workspace/super/state", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ ledger_dir: "", tickets: [], inbox: [], summary: SUPER_SUMMARY }),
    }),
  );
  await page.route("**/settings/layout", async (route) => {
    if (route.request().method() === "POST") {
      saved.layout = route.request().postDataJSON();
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ layout: saved.layout }) });
  });
  await page.routeWebSocket("**/ws/acp", (ws) => {
    ws.onMessage((raw) => {
      const msg = JSON.parse(String(raw)) as AcpRequest;
      const reply = (result: unknown) => ws.send(JSON.stringify({ jsonrpc: "2.0", id: msg.id, result }));
      const notify: AcpNotify = (method, params) => ws.send(JSON.stringify({ jsonrpc: "2.0", method, params }));
      if (acp?.(msg, reply, notify)) return;
      if (msg.method === "initialize") reply({ protocolVersion: 1, agentCapabilities: {} });
      else if (msg.method === "session/list") reply({ sessions: [] });
      else if (msg.method === "session/new") reply({ sessionId: "s1", configOptions: [] });
    });
  });
}

export async function connect(page: Page): Promise<void> {
  await page.goto("/");
  await page.getByLabel("ACP Bridge Token").fill("e2e-token");
  await page.keyboard.press("Enter");
  await expect(page.getByLabel("Agent prompt")).toBeEnabled();
}
