import { expect, test } from "@playwright/test";
import { connect, mockBridge } from "./bridge";

const FILE = { path: "main.py", added: 4, removed: 1, edits: 1 };
const check = (passed: boolean) => ({ command: "make test", passed, exit_code: passed ? 0 : 1, reason: "" });

/** The receipt each turn ends with, in order. */
const RECEIPTS = [
  { files: [], verification: null },
  { files: [FILE], verification: check(true) },
  { files: [FILE], verification: check(false) },
  { files: [FILE], verification: null },
];
const PROMPTS = ["Explain this repo", "Fix the discount bug", "Add a test for it", "Rename the helper"];

test("the proof trail shows what each turn proved and jumps to it", async ({ page }) => {
  let turn = 0;
  await page.setViewportSize({ width: 1440, height: 620 });
  await mockBridge(page, { layout: null }, (msg, reply) => {
    if (msg.method !== "session/prompt") return false;
    const receipt = RECEIPTS[turn % RECEIPTS.length];
    turn += 1;
    reply({
      stopReason: "end_turn",
      _meta: {
        agentForge: {
          receipt: {
            ...receipt,
            commands: [{ command: "make test", exit_code: 0, duration_ms: 1200 }],
            tokens: { prompt: 900, completion: 100, total: 1000 },
            cost_usd: 0.002,
            duration_seconds: 9,
            tool_calls: 3,
            state: "completed",
          },
        },
      },
    });
    return true;
  });
  await connect(page);

  const trail = page.getByRole("navigation", { name: "Proof trail" });
  for (const [idx, prompt] of PROMPTS.entries()) {
    await page.getByLabel("Agent prompt").fill(prompt);
    await page.keyboard.press("Enter");
    await expect(page.getByRole("region", { name: "Turn receipt" })).toHaveCount(idx + 1);
    // One turn needs no trail.
    await expect(trail).toHaveCount(idx === 0 ? 0 : 1);
  }

  await expect(trail.getByRole("button")).toHaveCount(4);
  await expect(trail.getByRole("button", { name: "Turn 2, Verified: Fix the discount bug" })).toBeVisible();
  await expect(trail.getByRole("button", { name: /^Turn 3, Failed/ })).toBeVisible();
  const last = trail.getByRole("button", { name: /^Turn 4, Changed files, not checked/ });
  await expect(last).toHaveAttribute("aria-current", "step");

  const first = trail.getByRole("button", { name: /^Turn 1, No file changes/ });
  await expect(page.locator(".timeline-user").first()).not.toBeInViewport();
  await first.click();
  await expect(page.locator(".timeline-user").first()).toBeInViewport();
  await expect(first).toHaveAttribute("aria-current", "step");

  // The turn that changed nothing keeps its receipt to one line; the others are open.
  await expect(page.locator(".turn-receipt.is-collapsed")).toHaveCount(1);

  await trail.getByRole("button", { name: /^Turn 2/ }).hover();
  await expect(trail.locator(".proof-peek")).toContainText("1 file +4 −1");
  await page.screenshot({ path: "test-results/proof-trail.png" });
});
