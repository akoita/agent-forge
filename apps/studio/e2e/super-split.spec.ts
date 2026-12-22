import { expect, test, type Route } from "@playwright/test";
import { connect, mockBridge } from "./bridge";

const ID = "tkt-aaaaaaaaaa";

const THREAD = {
  id: ID,
  title: "Review: three riskiest modules",
  status: "ready",
  state: "ready",
  kind: "implement",
  checked: true,
  unchecked: false,
  detail: "Checks passed",
  current_step: "",
  steps: 8,
  attempts: 1,
  branch: `agent-forge/super/${ID}`,
  created_at: "2026-12-12T00:00:00Z",
  updated_at: "2026-12-12T00:00:00Z",
  started_at: null,
  finished_at: null,
  queued_notes: 0,
  live: false,
};

const json = (route: Route, body: unknown) =>
  route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });

test("the Super-Agent keeps one header bar and a draggable thread divider", async ({ page }) => {
  const saved: { layout: unknown } = { layout: null };
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockBridge(page, saved);
  await page.route("**/workspace/super/threads", (route) =>
    json(route, {
      threads: [THREAD],
      counts: { ready: 1 },
      settings: {
        verify_command: null,
        configured_verify_command: "",
        effective_verify_command: "",
        provider: "",
        model: "",
        on_ready: "ask",
        configured_on_ready: "ask",
      },
    }),
  );
  await page.route(`**/workspace/super/threads/${ID}`, (route) =>
    json(route, {
      ...THREAD,
      goal: "Review the three riskiest modules.",
      follow_ups: [],
      pending_notes: [],
      verification_summary: "Checks passed",
      blocked_reason: "",
      activity: [],
      conversation: [],
    }),
  );
  await connect(page);
  await page.getByRole("button", { name: "Super-Agent" }).click();

  // The thread summary sits in the panel header: no second bar under it.
  const panel = page.getByRole("complementary", { name: "Super-Agent" });
  const header = page.getByRole("group", { name: "Super-Agent controls" });
  const toggle = header.getByRole("button", { name: /All threads/ });
  await expect(toggle).toBeVisible();
  await expect(panel.getByRole("region", { name: "Threads" })).toHaveCount(0);
  await toggle.click();
  await panel.getByRole("button", { name: `Open thread ${THREAD.title}` }).click();
  await toggle.click();

  // The open thread sits beside the chat; drag the divider to widen it.
  const side = panel.locator(".agent-split-side");
  await expect(side).toBeVisible();
  const before = (await side.boundingBox())!.width;

  // The two prompt boxes match: same height, same bottom edge, same width.
  const chatBox = (await panel.locator(".agent-split-main .composer-box").boundingBox())!;
  const threadBox = (await side.locator(".composer-box").boundingBox())!;
  expect(Math.abs(chatBox.height - threadBox.height)).toBeLessThanOrEqual(1);
  expect(Math.abs(chatBox.y - threadBox.y)).toBeLessThanOrEqual(1);
  expect(Math.abs(chatBox.width - threadBox.width)).toBeLessThanOrEqual(1);
  await page.screenshot({ path: "test-results/super-prompt-boxes.png" });
  const divider = panel.getByRole("separator", { name: "Resize thread panel" });
  const box = (await divider.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + 200);
  await page.mouse.down();
  await page.mouse.move(box.x - 150, box.y + 200, { steps: 5 });
  await page.mouse.up();
  await expect.poll(async () => (await side.boundingBox())!.width).toBeGreaterThan(before + 100);
  await expect.poll(() => (saved.layout as { threadPaneWidth?: number } | null)?.threadPaneWidth ?? 0).toBeGreaterThan(50);
  await page.screenshot({ path: "test-results/super-one-bar.png" });
});
