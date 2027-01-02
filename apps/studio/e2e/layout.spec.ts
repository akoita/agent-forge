import { expect, test } from "@playwright/test";
import { connect, mockBridge } from "./bridge";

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

test("the Super-Agent chat and the editor share a resizable split", async ({ page }) => {
  const saved: { layout: unknown } = { layout: null };
  // Wide enough that the chat keeps its minimum width (#457) while the file pane grows.
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.route("**/workspace/file**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ path: "main.py", content: "print('hi')\n", size: 12, mtime_ns: 1 }),
    }),
  );
  await mockBridge(page, saved);
  await connect(page);

  await page.getByRole("button", { name: "Super-Agent", exact: true }).click();
  await page.getByRole("complementary", { name: "Workspace Explorer" }).getByText("main.py").click();
  const editor = page.locator(".studio-editor-column");
  await expect(editor).toBeVisible();
  const before = (await editor.boundingBox())!.width;
  expect(before).toBeGreaterThan(300);

  const handle = page.getByRole("separator", { name: "Resize file pane" });
  await handle.focus();
  for (let i = 0; i < 5; i += 1) await page.keyboard.press("ArrowLeft");
  await expect.poll(async () => (await editor.boundingBox())!.width).toBeGreaterThan(before + 50);
});

test("the side bar expands, collapses, hides, and remembers it", async ({ page }) => {
  const saved: { layout: unknown } = { layout: null };
  await mockBridge(page, saved);
  await connect(page);
  const bar = page.getByRole("navigation", { name: "Views" });
  await expect(bar.getByText("Sessions", { exact: true })).toHaveCount(0);

  await bar.getByRole("button", { name: "Expand" }).click();
  await expect(bar.getByText("Sessions", { exact: true })).toBeVisible();
  await expect.poll(() => (saved.layout as { activityExpanded?: boolean } | null)?.activityExpanded).toBe(true);
  await page.screenshot({ path: "test-results/activity-expanded.png" });

  await page.reload();
  await page.getByLabel("ACP Bridge Token").fill("e2e-token");
  await page.keyboard.press("Enter");
  await expect(bar.getByText("Sessions", { exact: true })).toBeVisible();
  await bar.getByRole("button", { name: "Collapse" }).click();
  await expect(bar.getByText("Sessions", { exact: true })).toHaveCount(0);

  // Hidden, it leaves no strip behind, and the same button or shortcut brings it back.
  await page.getByRole("button", { name: "Side bar" }).click();
  await expect(bar).toHaveCount(0);
  await expect.poll(() => (saved.layout as { activityHidden?: boolean } | null)?.activityHidden).toBe(true);
  expect((await page.locator(".studio-main").boundingBox())!.x).toBe(0);
  await page.reload();
  await page.getByLabel("ACP Bridge Token").fill("e2e-token");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Side bar" })).toHaveAttribute("aria-pressed", "false");
  await expect(bar).toHaveCount(0);
  await page.keyboard.press("Control+Shift+B");
  await expect(bar).toBeVisible();
});

test("side panels never squeeze the agent: files, sessions and memory replace each other", async ({ page }) => {
  const saved: { layout: unknown } = { layout: null };
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.route("**/workspace/file**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ path: "main.py", content: "print('hi')\n", size: 12, mtime_ns: 1 }),
    }),
  );
  await mockBridge(page, saved);
  await connect(page);

  await page.getByRole("button", { name: "Sessions", exact: true }).click();
  await expect(page.getByRole("complementary", { name: "Sessions" })).toBeVisible();
  await expect(page.getByRole("complementary", { name: "Workspace Explorer" })).toBeHidden();
  await page.getByRole("button", { name: "Memory" }).click();
  await expect(page.getByRole("complementary", { name: "Repository Memory Panel" })).toBeVisible();
  await expect(page.getByRole("complementary", { name: "Sessions" })).toBeHidden();
  await page.getByRole("button", { name: "Files", exact: true }).click();
  await expect(page.getByRole("complementary", { name: "Repository Memory Panel" })).toBeHidden();
  await page.getByRole("complementary", { name: "Workspace Explorer" }).getByText("main.py").click();
  await expect(page.locator(".studio-editor-column")).toBeVisible();

  const agentWidth = (await page.locator(".studio-agent-slot").boundingBox())!.width;
  expect(agentWidth).toBeGreaterThanOrEqual(460);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: "test-results/side-panels.png" });
});

for (const width of [1280, 1920]) {
  test(`the starter prompts sit 2x2 with the dry-run hint below them at ${width}px`, async ({ page }) => {
    const saved: { layout: unknown } = { layout: null };
    await page.setViewportSize({ width, height: 900 });
    await mockBridge(page, saved);
    await connect(page);

    const cards = page.locator(".starter-card");
    await expect(cards).toHaveCount(4);
    const boxes = await Promise.all([0, 1, 2, 3].map(async (i) => (await cards.nth(i).boundingBox())!));
    expect(new Set(boxes.map((b) => Math.round(b.x))).size).toBe(2);
    expect(new Set(boxes.map((b) => Math.round(b.y))).size).toBe(2);

    const hint = page.locator(".starter-prompts .model-health-dry");
    await expect(hint).toContainText("Try a dry run: a scripted model");
    const hintTop = (await hint.boundingBox())!.y;
    expect(hintTop - Math.max(...boxes.map((b) => b.y + b.height))).toBeGreaterThanOrEqual(8);
  });
}

for (const [width, height] of [[1024, 768], [1440, 900]]) {
  test(`bars do not pile up with files, chat, changes and terminal open at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.route("**/workspace/file**", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ path: "main.py", content: "print('hi')\n", size: 12, mtime_ns: 1 }),
      }),
    );
    await mockBridge(page, { layout: null });
    await connect(page);
    await page.getByRole("complementary", { name: "Workspace Explorer" }).getByText("main.py").click();
    await page.getByRole("button", { name: "Terminal", exact: true }).click();

    // The chat's own controls sit in the top bar, so the conversation starts right under it.
    const bar = (await page.locator(".studio-topbar").boundingBox())!;
    expect(bar.height).toBeLessThanOrEqual(41);
    await expect(page.locator(".studio-topbar").getByRole("group", { name: "Chat controls" })).toBeVisible();
    const conversation = (await page.locator(".agent-conversation").boundingBox())!;
    expect(conversation.y).toBeLessThanOrEqual(bar.y + bar.height + 1);

    // The right column has one header above its content.
    const code = (await page.locator(".editor-split").boundingBox())!;
    expect(code.y - bar.height).toBeLessThanOrEqual(40);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });
}

test("a status message stays beside the side bar, off Settings", async ({ page }) => {
  await mockBridge(page, { layout: null });
  await connect(page);
  const bar = page.getByRole("navigation", { name: "Views" });
  const note = page.locator(".studio-footer.is-note");
  const refresh = async () => {
    await page.keyboard.press("Control+Shift+P");
    await page.getByPlaceholder(/command/i).fill("Refresh");
    await page.keyboard.press("Enter");
    await expect(note).toBeVisible();
    return (await note.boundingBox())!.x;
  };
  const barEnd = async () => {
    const box = (await bar.boundingBox())!;
    return box.x + box.width;
  };
  await expect(note).toHaveCount(0);
  expect(await refresh()).toBeGreaterThanOrEqual(await barEnd());
  await bar.getByRole("button", { name: "Expand" }).click();
  expect(await refresh()).toBeGreaterThanOrEqual(await barEnd());
});
