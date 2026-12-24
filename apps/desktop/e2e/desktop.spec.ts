import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { _electron as electron, expect, test } from "@playwright/test";

const repo = path.resolve(import.meta.dirname, "../../..");
const agentForge = process.env.AGENT_FORGE_BIN ?? path.join(repo, ".venv/bin/agent-forge");

/** Chromium's sandbox refuses to run as root, as in some containers. CI runs with it on. */
const rootArgs = process.getuid?.() === 0 ? ["--no-sandbox"] : [];

test("starts Studio, signs in, survives a reload and stops Studio on quit", async () => {
  const dir = mkdtempSync(path.join(tmpdir(), "af-desktop-"));
  const [home, userData, workspace] = ["home", "data", "project"].map((name) => path.join(dir, name));
  for (const folder of [home, userData, workspace]) mkdirSync(folder!);
  writeFileSync(path.join(workspace!, "hello.txt"), "hi\n");
  writeFileSync(
    path.join(userData!, "desktop.json"),
    JSON.stringify({
      command: [agentForge, "studio", "--ready-json", "--port", "0", "--no-rebuild-ui", "--workspace", workspace],
    }),
  );
  const app = await electron.launch({
    args: [...rootArgs, `--user-data-dir=${userData}`, path.resolve(import.meta.dirname, "..")],
    env: { ...(process.env as Record<string, string>), HOME: home!, NODE_OPTIONS: "" },
  });
  const page = await app.firstWindow();
  const file = page.getByText("hello.txt", { exact: true });
  await expect(file).toBeVisible({ timeout: 40_000 });

  const origin = new URL(page.url()).origin;
  expect(page.url()).not.toContain("token");
  if (process.platform !== "darwin") {
    // Studio's top bar is the title bar, and its controls stay clear of the window buttons.
    const clear = await page.evaluate(() => {
      const overlay = (navigator as unknown as { windowControlsOverlay: { getTitlebarAreaRect(): DOMRect } }).windowControlsOverlay;
      const buttons = [...document.querySelectorAll(".studio-topbar button")].map((b) => b.getBoundingClientRect().right);
      return { free: innerWidth - overlay.getTitlebarAreaRect().right, over: Math.max(...buttons) - overlay.getTitlebarAreaRect().right };
    });
    expect(clear.free).toBeGreaterThan(0);
    expect(clear.over).toBeLessThanOrEqual(0);
  }
  // The page is plain web content: no Node.js, and no way out of Studio's origin.
  expect(await page.evaluate(() => typeof (globalThis as { require?: unknown }).require)).toBe("undefined");
  await page.evaluate(() => {
    window.location.href = "https://example.com/";
  });
  await page.waitForTimeout(1_000);
  const shown = await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0]!.webContents.getURL());
  expect(new URL(shown).origin).toBe(origin);

  await app.evaluate(({ Menu }) => {
    const view = Menu.getApplicationMenu()!.items.find((item) => item.label === "View")!;
    view.submenu!.items.find((item) => item.label === "Reload")!.click();
  });
  await expect(file).toBeVisible();

  const second = app.waitForEvent("window");
  await app.evaluate(({ Menu }) => {
    const menu = Menu.getApplicationMenu()!.items.find((item) => item.label === "File")!;
    menu.submenu!.items.find((item) => item.label === "New Window")!.click();
  });
  await expect((await second).getByText("hello.txt", { exact: true })).toBeVisible();

  // Quit from Studio's own menu: with an unsent prompt it asks first, and Cancel keeps the app open.
  const asked = await app.evaluateHandle(({ dialog }) => {
    const seen: string[] = [];
    dialog.showMessageBox = (async (...args: unknown[]) => {
      seen.push((args.at(-1) as { detail: string }).detail);
      return { response: seen.length === 1 ? 1 : 0, checkboxChecked: false };
    }) as typeof dialog.showMessageBox;
    return seen;
  });
  const quit = async () => {
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    await page.getByRole("menuitem", { name: "Quit" }).click();
  };
  await page.locator("textarea").first().fill("half a prompt");
  await quit();
  await expect.poll(() => asked.evaluate((seen) => seen.length)).toBe(1);
  expect(await asked.evaluate((seen) => seen[0])).toContain("unsent prompt");
  await expect(file).toBeVisible();
  const closed = app.waitForEvent("close");
  await quit();
  await closed;
  await expect.poll(() => fetch(`${origin}/healthz`).then(() => "up", () => "down")).toBe("down");
});
