import { expect, test } from "@playwright/test";
import { connect, mockBridge } from "./bridge";

const LAYOUT = { editorWidth: 40, explorerWidth: 240, explorerCollapsed: false, focus: "agent" };

for (const theme of ["dark", "light", "contrast"] as const) {
  test(`renders the ${theme} theme`, async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await mockBridge(page, { layout: { ...LAYOUT, theme } });
    await connect(page);
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    await expect(page).toHaveScreenshot(`studio-${theme}.png`, { animations: "disabled", caret: "hide" });
  });
}

test("follows the OS until a theme is picked, and saves the pick", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  const saved: { layout: unknown } = { layout: { ...LAYOUT, theme: "system" } };
  await mockBridge(page, saved);
  await connect(page);
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");

  await page.emulateMedia({ colorScheme: "dark" });
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");

  // The activity bar steps System → Dark → Light → High contrast.
  const button = page.getByRole("button", { name: "Theme" });
  await button.click();
  await button.click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await expect.poll(() => (saved.layout as { theme?: string }).theme).toBe("light");
});
