import { expect, test, type Page } from "@playwright/test";

/** A bridge that remembers the layout it is sent, like the real one. */
async function mockBridge(page: Page, saved: { layout: unknown }): Promise<void> {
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
  await page.route("**/settings/layout", async (route) => {
    if (route.request().method() === "POST") {
      saved.layout = route.request().postDataJSON();
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ layout: saved.layout }) });
  });
  await page.routeWebSocket("**/ws/acp", (ws) => {
    ws.onMessage((raw) => {
      const msg = JSON.parse(String(raw)) as { id?: number; method?: string };
      const reply = (result: unknown) => ws.send(JSON.stringify({ jsonrpc: "2.0", id: msg.id, result }));
      if (msg.method === "initialize") reply({ protocolVersion: 1, agentCapabilities: {} });
      else if (msg.method === "session/list") reply({ sessions: [] });
      else if (msg.method === "session/new") reply({ sessionId: "s1", configOptions: [] });
    });
  });
}

async function connect(page: Page): Promise<void> {
  await page.goto("/");
  await page.getByLabel("ACP Bridge Token").fill("e2e-token");
  await page.keyboard.press("Enter");
  await expect(page.getByLabel("Agent prompt")).toBeEnabled();
}

for (const width of [1280, 1920]) {
  test(`keeps the layout across reloads at ${width}px, keyboard only`, async ({ page }) => {
    const saved: { layout: unknown } = { layout: null };
    await page.setViewportSize({ width, height: 900 });
    await mockBridge(page, saved);
    await connect(page);

    // No horizontal scrolling at this width.
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

    // Widen the explorer from the keyboard.
    const explorerHandle = page.getByRole("separator", { name: "Resize file explorer" });
    await explorerHandle.focus();
    await page.keyboard.press("ArrowRight");
    await page.keyboard.press("ArrowRight");
    await expect(explorerHandle).toHaveAttribute("aria-valuenow", "272");

    // Editor focus, then hide the files.
    await page.keyboard.press("Control+Shift+E");
    await expect(page.getByRole("button", { name: "Focus" })).toHaveAttribute("aria-pressed", "true");
    await page.keyboard.press("Control+Shift+E");
    await page.keyboard.press("Control+Shift+E");
    await expect.poll(() => (saved.layout as { focus?: string } | null)?.focus).toBe("editor");

    await page.reload();
    await page.getByLabel("ACP Bridge Token").fill("e2e-token");
    await page.keyboard.press("Enter");
    await expect(page.getByLabel("Agent prompt")).toBeEnabled();
    await expect(page.getByRole("separator", { name: "Resize file explorer" })).toHaveAttribute("aria-valuenow", "272");
    await expect(page.getByRole("button", { name: "Focus" })).toHaveAttribute("aria-pressed", "true");

    await page.keyboard.press("Control+B");
    await expect(page.getByRole("complementary", { name: "Workspace Explorer" })).toBeHidden();
    await expect.poll(() => (saved.layout as { explorerCollapsed?: boolean } | null)?.explorerCollapsed).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });
}
