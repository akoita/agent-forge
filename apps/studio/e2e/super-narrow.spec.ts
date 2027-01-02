import { expect, test, type Route } from "@playwright/test";
import { connect, mockBridge } from "./bridge";

const base = {
  state: "ready", kind: "implement", checked: false, unchecked: false, detail: "", current_step: "",
  steps: 8, attempts: 1, branch: "", created_at: "2026-12-12T00:00:00Z", updated_at: "2026-12-12T00:00:00Z",
  started_at: 1, finished_at: null, queued_notes: 0, live: false, chat_id: "s1",
};
const THREADS = [
  { ...base, id: "tkt-aaaaaaaaaa", title: "Return 404 with a JSON error body for unknown pet ids", status: "ready", unchecked: true, branch: "agent-forge/super/tkt-aaaaaaaaaa", detail: "Not checked: no verify command is set. Review the diff before you merge it.", has_diff: true },
  { ...base, id: "tkt-bbbbbbbbbb", title: "Validate new pets: name required and non-blank", status: "running", live: true, current_step: "shell mvn -q test", state: "dispatched" },
  { ...base, id: "tkt-cccccccccc", title: "Add GET endpoint to search pets by name", status: "checking", live: true, state: "verifying" },
  { ...base, id: "tkt-dddddddddd", title: "Investigate: run the full test suite today", kind: "investigate", status: "needs_you", detail: "Ticket token budget (6400000) exceeds max_total_tokens (6000000)." },
];
const json = (route: Route, body: unknown) =>
  route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });

test("the Super-Agent fits a 1024x768 window with threads, a thread open and settings", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await mockBridge(page, { layout: null });
  await page.route("**/workspace/super/threads", (route) =>
    json(route, {
      threads: THREADS, counts: { ready: 1, running: 1, checking: 1, needs_you: 1 },
      settings: { verify_command: null, configured_verify_command: "", effective_verify_command: "", provider: "", model: "", on_ready: "ask", configured_on_ready: "ask", network: "off" },
    }),
  );
  await page.route("**/workspace/super/threads/tkt-aaaaaaaaaa", (route) =>
    json(route, { ...THREADS[0], goal: "Return 404 ...", follow_ups: [], pending_notes: [], verification_summary: "", blocked_reason: "", activity: [], conversation: [] }),
  );
  await connect(page);
  await page.getByRole("button", { name: "Super-Agent", exact: true }).click();
  const panel = page.getByRole("complementary", { name: "Chat" });
  const header = page.getByRole("group", { name: "Chat controls" });
  const toggle = header.getByRole("button", { name: /^Threads/ });
  await toggle.click();
  await panel.getByRole("button", { name: `Open thread ${THREADS[0].title}` }).click();
  await toggle.click();

  // One header row, with one thread control.
  expect((await header.boundingBox())!.height).toBeLessThanOrEqual(52);
  await page.screenshot({ path: "test-results/super-narrow.png" });
  await expect(header.getByTitle("1 needs you")).toBeVisible();
  // A card title in the narrow chat column keeps its width beside its status.
  const card = panel.getByLabel(`Thread card ${THREADS[0].title}`);
  const title = card.locator(".thread-card-title");
  expect((await title.boundingBox())!.width).toBeGreaterThan(200);

  // Settings and an open thread together never push the page past the window.
  await toggle.click();
  await expect(panel.getByTitle("1 unchecked")).toBeVisible();
  await panel.getByRole("group", { name: "Threads menu" }).getByRole("button", { name: "Thread settings" }).click();
  const size = await page.evaluate(() => ({
    width: document.documentElement.scrollWidth,
    height: document.documentElement.scrollHeight,
  }));
  expect(size).toEqual({ width: 1024, height: 768 });
});
