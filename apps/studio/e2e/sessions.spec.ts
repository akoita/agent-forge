import { expect, test } from "@playwright/test";
import { type AcpRequest, connect, mockBridge } from "./bridge";

const LAYOUT = { editorWidth: 40, explorerWidth: 240, explorerCollapsed: true, focus: "agent" };
const HOUR = 3_600_000;

function sessionList(titles: Record<string, string>) {
  const now = Date.now();
  return [
    {
      sessionId: "s1",
      cwd: "/tmp/e2e-repo",
      title: titles.s1 ?? "Add a /health endpoint with a test",
      updatedAt: new Date(now - 5 * 60_000).toISOString(),
      _meta: { turnCount: 3, outcome: "verified" },
    },
    {
      sessionId: "s2",
      cwd: "/tmp/e2e-repo",
      title: titles.s2 ?? "Fork of Add a /health endpoint with a test",
      updatedAt: new Date(now - 2 * HOUR).toISOString(),
      _meta: { turnCount: 2, outcome: "failed", forkedFrom: "s1" },
    },
    {
      sessionId: "s3",
      cwd: "/tmp/e2e-repo",
      title: titles.s3 ?? "Explain how the repository is organized",
      updatedAt: new Date(now - 26 * HOUR).toISOString(),
      _meta: { turnCount: 1, outcome: "done" },
    },
  ];
}

for (const theme of ["dark", "light"] as const) {
  test(`the session sidebar shows status and last activity (${theme})`, async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await mockBridge(page, { layout: { ...LAYOUT, theme } }, (msg, reply) => {
      if (msg.method === "session/list") reply({ sessions: sessionList({}) });
      else return false;
      return true;
    });
    await connect(page);
    await page.getByRole("button", { name: "Sessions", exact: true }).click();
    const sidebar = page.getByRole("complementary", { name: "Sessions" });
    await expect(sidebar.getByRole("listitem")).toHaveCount(3);
    await expect(sidebar.getByText("Verified")).toBeVisible();
    await expect(sidebar.getByText("Failed")).toBeVisible();
    await expect(sidebar.getByLabel("Forked from Add a /health endpoint with a test")).toBeVisible();
    await expect(sidebar).toHaveScreenshot(`sessions-${theme}.png`, { animations: "disabled", caret: "hide" });
  });
}

test("a reload reopens the newest session instead of starting an empty one", async ({ page }) => {
  const created: AcpRequest["params"][] = [];
  const loads: AcpRequest["params"][] = [];
  await mockBridge(page, { layout: LAYOUT }, (msg, reply) => {
    if (msg.method === "session/list") reply({ sessions: sessionList({}) });
    else if (msg.method === "session/new") {
      created.push(msg.params);
      reply({ sessionId: "s-new", configOptions: [] });
    } else if (msg.method === "session/load") {
      loads.push(msg.params);
      reply({ configOptions: [] });
    } else return false;
    return true;
  });
  await connect(page);
  await expect.poll(() => loads.map((p) => p?.sessionId)).toEqual(["s1"]);
  expect(created).toEqual([]);
});

test("search, rename and switch sessions from the sidebar", async ({ page }) => {
  const titles: Record<string, string> = {};
  const loads: AcpRequest["params"][] = [];
  await mockBridge(page, { layout: LAYOUT }, (msg, reply) => {
    if (msg.method === "session/list") reply({ sessions: sessionList(titles) });
    else if (msg.method === "_agentforge/session/rename") {
      const { sessionId, title } = msg.params as { sessionId: string; title: string };
      titles[sessionId] = title;
      reply({ sessionId, title });
    } else if (msg.method === "session/load") {
      loads.push(msg.params);
      reply({ configOptions: [] });
    } else return false;
    return true;
  });
  await connect(page);
  await page.keyboard.press("Control+Shift+S");
  const sidebar = page.getByRole("complementary", { name: "Sessions" });
  await expect(sidebar).toBeVisible();

  await sidebar.getByLabel("Search sessions").fill("explain");
  await expect(sidebar.getByRole("listitem")).toHaveCount(1);
  await sidebar.getByLabel("Search sessions").fill("");

  const item = sidebar.getByRole("button", { name: /^Explain how/ });
  await item.focus();
  await page.keyboard.press("F2");
  const input = sidebar.getByLabel("Rename Explain how the repository is organized");
  await input.fill("Repository tour");
  await input.press("Enter");
  await expect(sidebar.getByRole("button", { name: /^Repository tour/ })).toBeFocused();

  await sidebar.getByRole("button", { name: /^Repository tour/ }).click();
  await expect.poll(() => loads.map((p) => p?.sessionId)).toContain("s3");
});

test("forking a turn opens a new session with that turn's files", async ({ page }) => {
  const forks: AcpRequest["params"][] = [];
  const loads: string[] = [];
  let forked = false;
  await mockBridge(page, { layout: LAYOUT }, (msg, reply) => {
    if (msg.method === "session/list") {
      reply({
        sessions: forked
          ? [
              {
                sessionId: "s9",
                cwd: "/tmp/e2e-repo",
                title: "Fork of rename the helper",
                updatedAt: new Date().toISOString(),
                _meta: { turnCount: 1, forkedFrom: "s1" },
              },
            ]
          : [],
      });
    } else if (msg.method === "session/prompt") reply({ stopReason: "end_turn" });
    else if (msg.method === "_agentforge/session/fork") {
      forks.push(msg.params);
      forked = true;
      reply({
        sessionId: "s9",
        title: "Fork of rename the helper",
        turnsKept: 1,
        code: "restored",
        restored: ["main.py"],
        deleted: [],
        undoCheckpointId: "cp-undo",
      });
    } else if (msg.method === "session/load") {
      loads.push(String(msg.params?.sessionId));
      reply({ configOptions: [] });
    } else return false;
    return true;
  });
  await connect(page);

  await page.getByLabel("Agent prompt").fill("rename the helper");
  await page.keyboard.press("Enter");
  const userTurn = page.locator(".timeline-user").filter({ hasText: "rename the helper" });
  await expect(userTurn).toBeVisible();
  await userTurn.hover();
  await userTurn.getByRole("button", { name: "Fork" }).click();
  const menu = page.getByRole("menu", { name: "Fork from turn 1" });
  await menu.getByRole("menuitem", { name: /Fork with files/ }).click();

  await expect(page.getByText("Forked turn 1 into “Fork of rename the helper”, 1 file put back to that turn")).toBeVisible();
  expect(forks).toEqual([{ sessionId: "s1", turn: 1, code: true }]);
  expect(loads).toContain("s9");
});
