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
          { provider: "gemini", envVar: "GEMINI_API_KEY", source: null, last4: null, hasStoredKey: false, storedLast4: null, canTest: true, keyUrl: "https://aistudio.google.com/apikey", keyNote: "A free one works, with a daily limit." },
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
  await page.getByRole("button", { name: "Settings" }).click();
  await page.getByRole("menuitem", { name: "API keys…" }).click();
  const dialog = page.getByRole("dialog", { name: "API keys" });
  await expect(dialog.locator('[data-provider="anthropic"]')).toContainText("From environment");
  await expect(dialog.locator('[data-provider="openai"]')).toContainText("Saved");
  const gemini = dialog.locator('[data-provider="gemini"]');
  await expect(gemini.getByRole("link", { name: "Get a key" })).toHaveAttribute("href", /aistudio\.google\.com/);
  await expect(gemini).toContainText("A free one works");
  await expect(dialog).toHaveScreenshot("api-keys-dark.png", { animations: "disabled", caret: "hide" });
  await dialog.getByRole("button", { name: "Close API keys" }).click();
  await expect(dialog).toBeHidden();
});

test("Help shows which version runs", async ({ page }) => {
  await page.route("**/healthz", (route) => route.fulfill({ json: { status: "ok", version: "1.2.3" } }));
  await page.getByRole("button", { name: "Help", exact: true }).click();
  await page.getByRole("menuitem", { name: "About Agent Forge Studio" }).click();
  const dialog = page.getByRole("dialog", { name: "About Agent Forge Studio" });
  await expect(dialog).toContainText("1.2.3");
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test.describe("without a folder", () => {
  test.beforeEach(async ({ page }) => {
    // Studio started without --workspace: the bridge reports no folder.
    await page.route("**/auth/session", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ csrfToken: "e2e-csrf", expiresIn: 3600, workspaceRoot: null }),
      }),
    );
  });

  test("Studio opens on a prompt box that needs no folder", async ({ page }) => {
    const scratch = { root: "/data/conversations", name: "Conversations", scratch: true };
    let opened = false;
    await page.route("**/workspace/scratch", (route) => {
      opened = true;
      return route.fulfill({ json: { workspaceRoot: scratch.root } });
    });
    await page.route("**/workspace/projects", (route) =>
      route.fulfill({
        json: {
          projects: opened ? [scratch] : [],
          defaultProject: opened ? scratch.root : null,
          recent: [{ root: "/home/dev/petstore", name: "petstore" }],
        },
      }),
    );
    await page.goto("/");
    await page.getByLabel("ACP Bridge Token").fill("e2e-token");
    await page.keyboard.press("Enter");
    await expect(page.locator("textarea").first()).toBeFocused();
    const project = page.getByRole("group", { name: "Work in a project" });
    await expect(project.getByRole("button", { name: "petstore" })).toBeVisible();
    await project.getByRole("button", { name: "Open folder" }).click();
    await expect(page.getByRole("dialog", { name: "Open a folder" })).toBeVisible();
  });

  test("Studio suggests a folder when it cannot start a conversation", async ({ page }) => {
    await page.goto("/");
    await page.getByLabel("ACP Bridge Token").fill("e2e-token");
    await page.keyboard.press("Enter");
    const welcome = page.getByRole("region", { name: "Welcome to Agent Forge Studio" });
    await expect(welcome.getByRole("button", { name: "Open folder" })).toBeVisible();
    await expect(page.getByRole("dialog", { name: "Open a folder" })).toHaveCount(0);

    // The rest of Studio works before a folder is picked.
    await page.getByRole("button", { name: "Settings" }).click();
    await page.getByRole("menuitem", { name: "API keys…" }).click();
    const keys = page.getByRole("dialog", { name: "API keys" });
    await expect(keys).toBeVisible();
    await keys.getByRole("button", { name: "Close API keys" }).click();

    // The picker opens on request and closes without a folder.
    await welcome.getByRole("button", { name: "Open folder" }).click();
    const picker = page.getByRole("dialog", { name: "Open a folder" });
    await expect(picker).toBeVisible();
    await picker.getByRole("button", { name: "Cancel" }).click();
    await expect(picker).toBeHidden();
  });
});
