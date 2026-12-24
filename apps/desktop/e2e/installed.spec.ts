import { mkdirSync, mkdtempSync, readdirSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { _electron as electron, expect, test } from "@playwright/test";

/** The program an installer put on this computer. */
const program = process.env.DESKTOP_APP;
const rootArgs = process.getuid?.() === 0 ? ["--no-sandbox"] : [];

test("an installed app starts its own Agent Forge, with nothing set up", async () => {
  test.skip(!program, "DESKTOP_APP names no installed app");
  const dir = mkdtempSync(path.join(tmpdir(), "af-installed-"));
  const home = path.join(dir, "home");
  mkdirSync(home);
  const app = await electron.launch({
    executablePath: program!,
    args: [...rootArgs, `--user-data-dir=${path.join(dir, "data")}`],
    env: { ...(process.env as Record<string, string>), HOME: home },
  });
  expect(await app.evaluate(({ app: running }) => running.isPackaged)).toBe(true);
  const page = await app.firstWindow();

  if (process.platform === "win32" && !process.env.DESKTOP_WSL) {
    // Without WSL there is no Studio to start: check what the installer shipped.
    await expect(page.getByText("Starting Agent Forge Studio")).toBeVisible();
    const resources = path.join(path.dirname(program!), "resources");
    expect(readdirSync(resources).filter((name) => /^runtime-.*\.tar\.gz$/.test(name))).toHaveLength(1);
    app.process().kill();
    return;
  }

  await expect(page.locator(".studio-topbar")).toBeVisible({ timeout: 50_000 });
  const { origin } = new URL(page.url());
  expect(origin).toContain("127.0.0.1");
  await app.close();
  await expect.poll(() => fetch(`${origin}/healthz`).then(() => "up", () => "down")).toBe("down");
});
