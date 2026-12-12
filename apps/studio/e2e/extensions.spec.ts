import { expect, test, type Page } from "@playwright/test";

const EXTENSIONS = {
  skills: [
    {
      name: "release-notes",
      description: "Write release notes from the git log. Use when asked for a changelog.",
      scope: "project",
      plugin: "",
      location: ".agents/skills/release-notes/SKILL.md",
      modelInvocable: true,
      license: "",
      compatibility: "",
    },
    {
      name: "deploy",
      description: "Deploy the app to staging.",
      scope: "plugin",
      plugin: "devtools",
      location: "~/.agent-forge/plugins/devtools/skills/deploy/SKILL.md",
      modelInvocable: true,
      license: "",
      compatibility: "",
    },
  ],
  plugins: [
    {
      name: "devtools",
      version: "1.2.0",
      description: "Deploy helpers",
      scope: "user",
      format: "agent-plugins",
      enabled: true,
      location: "~/.agent-forge/plugins/devtools",
      skills: ["deploy"],
      mcpServers: ["devtools-api"],
      hooks: 1,
      notes: [],
    },
  ],
  hooks: [
    {
      event: "pre_tool",
      standardEvent: "PreToolUse",
      matcher: "Bash",
      command: "~/hooks/no_rm.sh",
      name: "",
      source: "~/.agent-forge/hooks.json",
    },
  ],
  blocked: [{ kind: "plugin", path: ".agent-forge/plugins/theirs", allow: "plugins.allow_project = true" }],
  warnings: [],
};

/** Minimal bridge: one folder, skills offered as commands, and an extensions listing. */
async function mockBridge(page: Page, prompts: string[]): Promise<void> {
  const json = (body: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  await page.route("**/auth/session", (route) =>
    route.fulfill(json({ csrfToken: "e2e-csrf", expiresIn: 3600, workspaceRoot: "/tmp/e2e-repo" })),
  );
  await page.route("**/workspace/tree**", (route) => route.fulfill(json({ entries: [] })));
  await page.route("**/workspace/git/status", (route) => route.fulfill(json({ branch: "main", entries: [] })));
  await page.route("**/workspace/extensions", (route) => route.fulfill(json(EXTENSIONS)));
  await page.routeWebSocket("**/ws/acp", (ws) => {
    ws.onMessage((raw) => {
      const msg = JSON.parse(String(raw)) as { id?: number; method?: string; params?: { prompt?: { text?: string }[] } };
      const reply = (result: unknown) => ws.send(JSON.stringify({ jsonrpc: "2.0", id: msg.id, result }));
      const update = (u: unknown) =>
        ws.send(JSON.stringify({ jsonrpc: "2.0", method: "session/update", params: { sessionId: "s1", update: u } }));
      if (msg.method === "initialize") {
        reply({ protocolVersion: 1, agentCapabilities: { loadSession: true } });
      } else if (msg.method === "session/list") {
        reply({ sessions: [] });
      } else if (msg.method === "session/new") {
        reply({ sessionId: "s1", configOptions: [] });
        update({
          sessionUpdate: "available_commands_update",
          availableCommands: [
            { name: "diff", description: "Inspect workspace Git status and diff." },
            ...EXTENSIONS.skills.map((skill) => ({
              name: skill.name,
              description: skill.description,
              input: { hint: "what to do with this skill" },
              _meta: { agentForge: { kind: "skill", scope: skill.scope } },
            })),
          ],
        });
      } else if (msg.method === "_agentforge/check_model") {
        reply({ provider: "anthropic", model: "m", status: "ok" });
      } else if (msg.method === "session/prompt") {
        prompts.push(msg.params?.prompt?.map((block) => block.text ?? "").join("") ?? "");
        update({ sessionUpdate: "agent_message_chunk", content: { type: "text", text: "Notes written." } });
        reply({ stopReason: "end_turn" });
      }
    });
  });
  await page.routeWebSocket("**/ws/terminal", (ws) => {
    ws.onMessage(() => ws.send(JSON.stringify({ type: "output", data: "PTY_READY\r\n" })));
  });
}

test("lists skills, plugins and hooks, and runs a skill from the prompt box", async ({ page }) => {
  const prompts: string[] = [];
  await mockBridge(page, prompts);
  await page.goto("/");
  await page.getByLabel("ACP Bridge Token").fill("e2e-token");
  await page.getByRole("button", { name: "Connect" }).click();
  const prompt = page.getByLabel("Agent prompt");
  await expect(prompt).toBeEnabled();

  // The view opens from the activity bar, in the slot Sessions and Repo memory use.
  await page.getByRole("button", { name: "Extensions", exact: true }).click();
  const panel = page.getByRole("complementary", { name: "Extensions Panel" });
  await expect(panel.getByText("/release-notes")).toBeVisible();
  await expect(panel.getByRole("tab", { name: /Skills\s*2/ })).toHaveAttribute("aria-selected", "true");

  await panel.getByRole("tab", { name: /Plugins/ }).click();
  await expect(panel.getByText("1 skill · 1 MCP server · 1 hook")).toBeVisible();
  await expect(panel.getByRole("note")).toContainText(".agent-forge/plugins/theirs");
  await expect(panel.getByRole("note")).toContainText("plugins.allow_project = true");

  await panel.getByRole("tab", { name: /Hooks/ }).click();
  await expect(panel.getByText("PreToolUse")).toBeVisible();
  await expect(panel.getByText("From ~/.agent-forge/hooks.json")).toBeVisible();

  // "Use" puts the skill in the prompt box; the user adds the request and sends it.
  await panel.getByRole("tab", { name: /Skills/ }).click();
  await panel.getByRole("button", { name: "Use skill release-notes" }).click();
  await expect(prompt).toHaveValue("/release-notes ");
  await prompt.pressSequentially("for v1.2");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Notes written.")).toBeVisible();
  expect(prompts).toEqual(["/release-notes for v1.2"]);

  // Typing "/" offers the same skills beside the built-in commands.
  await prompt.fill("/dep");
  await expect(page.getByRole("option", { name: /\/deploy/ })).toContainText("Skill · Deploy the app to staging.");

  // Opening Sessions takes the slot back.
  await page.getByRole("button", { name: "Sessions", exact: true }).click();
  await expect(panel).toBeHidden();
});
