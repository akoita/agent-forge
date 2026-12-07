import { expect, test, type Page } from "@playwright/test";
import { connect, mockBridge } from "./bridge";

// The editor column is open so the welcome screen shows beside the agent.
const LAYOUT = { editorWidth: 50, explorerWidth: 240, explorerCollapsed: false, focus: "editor", theme: "dark" };

async function mockDialogData(page: Page): Promise<void> {
  await page.route("**/workspace/browse**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        path: "/home/dev/projects",
        parent: "/home/dev",
        truncated: false,
        entries: [
          { name: "billing-api", path: "/home/dev/projects/billing-api" },
          { name: "e2e-repo", path: "/tmp/e2e-repo" },
          { name: "scripts", path: "/home/dev/projects/scripts" },
        ],
      }),
    }),
  );
  await page.route("**/settings/provider-keys", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        storePath: "/home/dev/.agent-forge/credentials.json",
        providers: [
          { provider: "anthropic", envVar: "ANTHROPIC_API_KEY", source: "env", last4: "9x2Q", hasStoredKey: false, storedLast4: null, canTest: true },
          { provider: "openai", envVar: "OPENAI_API_KEY", source: "stored", last4: "4mLp", hasStoredKey: true, storedLast4: "4mLp", canTest: true },
          { provider: "gemini", envVar: "GEMINI_API_KEY", source: null, last4: null, hasStoredKey: false, storedLast4: null, canTest: true },
        ],
      }),
    }),
  );
}

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await mockBridge(page, { layout: LAYOUT });
  await mockDialogData(page);
  await connect(page);
});

test("welcome screen shows the getting-started steps", async ({ page }) => {
  const welcome = page.getByRole("region", { name: "Welcome to Agent Forge Studio" });
  await expect(welcome.locator('[aria-current="step"]')).toContainText("Check the model");
  await expect(welcome).toHaveScreenshot("welcome-dark.png", { animations: "disabled", caret: "hide" });
});

test("folder picker lists subfolders and marks the open one", async ({ page }) => {
  await page.getByRole("button", { name: "Open Folder" }).click();
  const dialog = page.getByRole("dialog", { name: "Open a folder" });
  await expect(dialog.getByRole("button", { name: /e2e-repo\/.*Open now/ })).toBeVisible();
  await expect(dialog).toHaveScreenshot("folder-picker-dark.png", { animations: "disabled", caret: "hide" });

  // Up browses the parent; Esc closes.
  await dialog.getByRole("button", { name: "Up" }).click();
  await expect(page.getByLabel("Folder path")).toHaveValue("/home/dev/projects");
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test("API keys dialog shows each provider's key source", async ({ page }) => {
  await page.getByRole("button", { name: "API keys" }).first().click();
  const dialog = page.getByRole("dialog", { name: "API keys" });
  await expect(dialog.locator('[data-provider="anthropic"]')).toContainText("From environment");
  await expect(dialog.locator('[data-provider="openai"]')).toContainText("Saved");
  await expect(dialog.locator('[data-provider="gemini"]')).toContainText("No key");
  await expect(dialog).toHaveScreenshot("api-keys-dark.png", { animations: "disabled", caret: "hide" });
  await dialog.getByRole("button", { name: "Close API keys" }).click();
  await expect(dialog).toBeHidden();
});
