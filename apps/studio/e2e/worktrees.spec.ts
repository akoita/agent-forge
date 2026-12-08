import { expect, test } from "@playwright/test";
import { type AcpRequest, connect, mockBridge } from "./bridge";

const LAYOUT = { editorWidth: 50, explorerWidth: 240, explorerCollapsed: true, focus: "agent" };
const BRANCH = "agent-forge/session/sess_wt";

const receipt = (passed: boolean, cost: number, added: number) => ({
  runId: "r",
  files: [{ path: "app.py", added, removed: 2, edits: 1 }],
  commands: [{ command: "pytest -q", exitCode: passed ? 0 : 1, durationMs: 900 }],
  verification: { command: "pytest -q", passed, exitCode: passed ? 0 : 1, reason: "" },
  tokens: { prompt: 1200, completion: 300, total: 1500 },
  costUsd: cost,
  durationSeconds: 41,
  toolCalls: 5,
  state: "completed",
  protectedChanges: [],
  planChecks: [],
});

test("a worktree session runs beside another and merges from Changes", async ({ page }) => {
  const created: AcpRequest["params"][] = [];
  const merges: AcpRequest["params"][] = [];
  let merged = false;
  let releaseFirst: (() => void) | null = null;
  await mockBridge(page, { layout: LAYOUT }, (msg, reply) => {
    const p = msg.params ?? {};
    if (msg.method === "session/new") {
      created.push(p);
      const worktree = (p._meta as { agentForge?: { worktree?: boolean } } | undefined)?.agentForge?.worktree;
      reply(
        worktree
          ? {
              sessionId: "sess_wt",
              configOptions: [],
              _meta: { agentForge: { worktree: { branch: BRANCH, path: "/tmp/wt" } } },
            }
          : { sessionId: "s1", configOptions: [] },
      );
    } else if (msg.method === "session/list") {
      // Only sessions Studio created exist: on connect it reopens the newest one (#452).
      const ids = new Set(created.map((c) => ((c._meta as { agentForge?: unknown } | undefined)?.agentForge ? "sess_wt" : "s1")));
      reply({
        sessions: [
          {
            sessionId: "sess_wt",
            cwd: "/tmp/e2e-repo",
            title: "Add a /health endpoint",
            updatedAt: new Date().toISOString(),
            _meta: { turnCount: 0, worktreeBranch: merged ? null : BRANCH },
          },
          { sessionId: "s1", cwd: "/tmp/e2e-repo", title: "Explain the repo", updatedAt: new Date().toISOString() },
        ].filter((s) => ids.has(s.sessionId)),
      });
    } else if (msg.method === "session/prompt" && p.sessionId === "s1") {
      // The first session's turn stays open until the test lets it finish.
      releaseFirst = () => reply({ stopReason: "end_turn" });
    } else if (msg.method === "_agentforge/checkpoints/diff" && p.sessionId === "sess_wt") {
      reply({
        enabled: true,
        baseId: "b",
        worktree: merged ? null : { branch: BRANCH },
        turns: [],
        files: [],
      });
    } else if (msg.method === "_agentforge/session/merge") {
      merges.push(p);
      merged = true;
      reply({ status: "merged", branch: BRANCH, targetBranch: "main", detail: "", files: [], revision: "abc" });
    } else return false;
    return true;
  });
  await connect(page);

  // A turn runs in the first session; a second session starts beside it.
  await page.getByLabel("Agent prompt").fill("explain the repo");
  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: "Sessions", exact: true }).click();
  const sidebar = page.getByRole("complementary", { name: "Sessions" });
  await sidebar.getByRole("button", { name: "New session in its own worktree" }).click();
  expect((created.at(-1)?._meta as { agentForge: unknown }).agentForge).toEqual({ worktree: true });
  await expect(page.getByRole("button", { name: /⎇ sess_wt/ })).toBeVisible();
  const firstRow = sidebar.getByRole("listitem").filter({ hasText: "Explain the repo" });
  await expect(firstRow.getByText("Working")).toBeVisible();
  // The open session takes prompts while the other one works.
  await expect(page.getByLabel("Agent prompt")).toBeEnabled();

  releaseFirst?.();
  await expect(firstRow.getByText("Working")).toHaveCount(0);

  await page.getByRole("button", { name: /⎇ sess_wt/ }).click();
  const pane = page.getByRole("region", { name: "Changes to review" });
  await expect(pane.getByText(BRANCH)).toBeVisible();
  await pane.getByRole("button", { name: "Merge into your branch" }).click();
  await expect(page.getByText(`Merged ${BRANCH} into main. This session now works in your folder.`)).toBeVisible();
  expect(merges).toEqual([{ sessionId: "sess_wt" }]);
});

for (const theme of ["dark", "light"] as const) {
  test(`compare two sessions' receipts for the same prompt (${theme})`, async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await mockBridge(page, { layout: { ...LAYOUT, theme } }, (msg, reply) => {
      const p = msg.params ?? {};
      if (msg.method === "session/list") {
        reply({
          sessions: [
            {
              sessionId: "s1",
              cwd: "/tmp/e2e-repo",
              title: "Health endpoint, Haiku",
              updatedAt: new Date().toISOString(),
              _meta: { turnCount: 1, outcome: "verified", worktreeBranch: "agent-forge/session/s1" },
            },
            {
              sessionId: "s2",
              cwd: "/tmp/e2e-repo",
              title: "Health endpoint, Sonnet",
              updatedAt: new Date().toISOString(),
              _meta: { turnCount: 1, outcome: "failed", worktreeBranch: "agent-forge/session/s2" },
            },
          ],
        });
      } else if (msg.method === "_agentforge/session/receipts") {
        const prompt = "Add a /health endpoint with a test";
        reply({
          sessionId: p.sessionId,
          turns: [
            {
              turn: 1,
              prompt,
              receipt: p.sessionId === "s1" ? receipt(true, 0.0041, 14) : receipt(false, 0.0187, 22),
            },
          ],
        });
      } else return false;
      return true;
    });
    await connect(page);
    await page.keyboard.press("Control+Shift+S");
    const sidebar = page.getByRole("complementary", { name: "Sessions" });
    await sidebar.getByRole("button", { name: "Compare Health endpoint, Sonnet with the open session" }).click();
    const compare = page.getByRole("region", { name: "Compare sessions" });
    await expect(compare.getByText("Add a /health endpoint with a test")).toBeVisible();
    await expect(compare.getByRole("row", { name: /^Cost/ })).toHaveText(/\$0\.0041.*\$0\.0187/);
    await expect(compare).toHaveScreenshot(`compare-${theme}.png`, { animations: "disabled", caret: "hide" });
  });
}
