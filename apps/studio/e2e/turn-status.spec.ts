import { expect, test } from "@playwright/test";
import { connect, mockBridge } from "./bridge";

test("the top bar says once that the chat is working, then how the turn was checked", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  let finish: (() => void) | undefined;
  await mockBridge(page, { layout: null }, (msg, reply) => {
    if (msg.method !== "session/prompt") return false;
    const receipt = { files: [{ path: "app.py", added: 2, removed: 0, edits: 1 }] };
    finish = () => reply({ stopReason: "end_turn", _meta: { agentForge: { receipt } } });
    return true;
  });
  await connect(page);
  await page.getByLabel("Agent prompt").fill("Add a total");
  await page.keyboard.press("Enter");

  const bar = page.locator(".studio-topbar");
  await expect(bar.getByRole("button", { name: "Agent: running" })).toBeVisible();
  await expect(bar.getByText(/^running$/i)).toHaveCount(1);

  finish?.();
  await expect(bar.getByRole("button", { name: "Verify: unchecked" })).toBeVisible();
  await expect(bar.getByText(/^running$/i)).toHaveCount(0);
});
