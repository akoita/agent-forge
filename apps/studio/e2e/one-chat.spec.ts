import { expect, test } from "@playwright/test";
import { connect, mockBridge } from "./bridge";

for (const [width, height] of [[1024, 768], [1440, 900]]) {
  test(`switching to the Super-Agent moves nothing and keeps the draft at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await mockBridge(page, { layout: null });
    await connect(page);
    await page.getByRole("button", { name: "Terminal", exact: true }).click();
    const box = page.getByRole("textbox", { name: /prompt/i });
    await box.fill("Export to CSV and PDF");
    const pick = page.getByRole("group", { name: "Who takes this message" });
    await expect(pick.getByRole("button", { name: "Agent", exact: true })).toHaveAttribute("aria-pressed", "true");

    const places = () =>
      Promise.all(
        [".composer-box", ".agent-conversation", ".studio-editor-column", ".studio-topbar"].map((sel) =>
          page.locator(sel).first().boundingBox(),
        ),
      );
    const before = await places();
    await box.press("Control+Shift+A");
    await expect(pick.getByRole("button", { name: "Super-Agent" })).toHaveAttribute("aria-pressed", "true");
    await expect(box).toHaveValue("Export to CSV and PDF");
    await expect(box).toBeFocused();
    expect(await places()).toEqual(before);
    await expect(page.getByText("Split a feature into threads")).toBeVisible();
  });
}
