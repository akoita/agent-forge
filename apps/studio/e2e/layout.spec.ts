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
