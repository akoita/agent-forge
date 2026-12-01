import { expect, test, type Page } from "@playwright/test";

/** Minimal bridge: one folder, one file, an agent that runs one command. */
async function mockBridge(page: Page): Promise<void> {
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
      body: JSON.stringify({
        entries: [{ path: "main.py", name: "main.py", kind: "file", size: 15, mtime_ns: 1 }],
      }),
    }),
  );
  await page.route("**/workspace/git/status", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ branch: "main", entries: [] }) }),
  );
  await page.route("**/workspace/file**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ path: "main.py", content: "print('hi')\n", size: 12, mtime_ns: 1, encoding: "utf-8" }),
    }),
  );
  await page.routeWebSocket("**/ws/acp", (ws) => {
    ws.onMessage((raw) => {
      const msg = JSON.parse(String(raw)) as { id?: number; method?: string };
      const reply = (result: unknown) => ws.send(JSON.stringify({ jsonrpc: "2.0", id: msg.id, result }));
      const update = (u: unknown) =>
        ws.send(JSON.stringify({ jsonrpc: "2.0", method: "session/update", params: { sessionId: "s1", update: u } }));
      if (msg.method === "initialize") {
        reply({ protocolVersion: 1, agentCapabilities: { loadSession: true } });
      } else if (msg.method === "session/list") {
        reply({ sessions: [] });
      } else if (msg.method === "session/new") {
        reply({ sessionId: "s1", configOptions: [] });
      } else if (msg.method === "_agentforge/check_model") {
        reply({ provider: "anthropic", model: "m", status: "ok" });
      } else if (msg.method === "session/prompt") {
        update({ sessionUpdate: "tool_call", toolCallId: "t1", title: "run_shell", kind: "execute", status: "in_progress", rawInput: { command: "pytest -q tests" } });
        update({ sessionUpdate: "tool_call_update", toolCallId: "t1", status: "completed" });
        update({ sessionUpdate: "agent_message_chunk", content: { type: "text", text: "Tests pass." } });
        reply({ stopReason: "end_turn" });
      }
    });
  });
  await page.routeWebSocket("**/ws/terminal", (ws) => {
    ws.onMessage(() => ws.send(JSON.stringify({ type: "output", data: "PTY_READY\r\n" })));
  });
}

async function runFromPalette(page: Page, query: string): Promise<void> {
  await page.keyboard.press("Control+Shift+P");
  const palette = page.getByRole("dialog", { name: "Command palette" });
  await expect(palette).toBeVisible();
  await page.keyboard.type(query);
  await page.keyboard.press("Enter");
  await expect(palette).toBeHidden();
}

test("runs actions and finds history from the command palette", async ({ page }) => {
  await mockBridge(page);
  await page.goto("/");
  await page.getByLabel("ACP Bridge Token").fill("e2e-token");
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByLabel("Agent prompt")).toBeEnabled();

  // A turn that ran a command, so the palette has history to search.
  await page.getByLabel("Agent prompt").fill("Run the tests");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Tests pass.")).toBeVisible();
  await page.locator("body").click({ position: { x: 5, y: 5 } });

  // 1. Open the terminal.
  await runFromPalette(page, "terminal");
  await expect(page.getByTestId("xterm-container")).toBeVisible();

  // 2. Open the shortcuts reference.
  await runFromPalette(page, "keyboard shortcuts");
  const shortcuts = page.getByRole("dialog", { name: "Keyboard shortcuts" });
  await expect(shortcuts).toContainText("Show all actions");
  await shortcuts.getByRole("button", { name: "Close" }).click();

  // 3. Go to a file.
  await runFromPalette(page, "go to file");
  await expect(page.getByRole("dialog", { name: "Quick Open" })).toBeVisible();
  await page.keyboard.type("main");
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("monaco-container")).toBeVisible();

  // History: the command the agent ran comes back into the prompt box.
  await page.keyboard.press("Control+Shift+P");
  await page.keyboard.type("pytest");
  await expect(page.getByRole("option", { name: /Command: pytest -q tests/ })).toBeVisible();
  await page.keyboard.press("Enter");
  await expect(page.getByLabel("Agent prompt")).toHaveValue("Run `pytest -q tests`");
});
