import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { _electron as electron, expect, test, type ElectronApplication } from "@playwright/test";

/**
 * Replaces the installed app for real, so it runs only where CI asks for it.
 * UPDATE_FILE is the installer that a pretended release 99.0.0 offers.
 */
const program = process.env.DESKTOP_APP;
const update = process.env.UPDATE_FILE;
const windows = process.platform === "win32";
const rootArgs = process.getuid?.() === 0 ? ["--no-sandbox"] : [];

interface Page {
  agentForgeDesktop: {
    updates: { state(): Promise<{ phase: string; version: string | null } | null>; check(): Promise<void>; update(): Promise<void> };
  };
}

/** Answer the app's requests to GitHub with a newer release. */
async function pretendRelease(app: ElectronApplication, file: string, sha256: string): Promise<void> {
  await app.evaluate(
    ({ net }, { file: installer, sha256: sum, suffix }) => {
      const fs = process.getBuiltinModule("node:fs");
      const { Readable } = process.getBuiltinModule("node:stream");
      const base = "https://github.com/akoita/agent-forge/releases/download/v99.0.0/";
      const name = `agent-forge-studio-99.0.0-${suffix}`;
      const asset = (asked: string, size: number) => ({ name: asked, size, browser_download_url: base + asked });
      net.fetch = async (input) => {
        const url = String(input);
        if (url === "https://api.github.com/repos/akoita/agent-forge/releases/latest") {
          return Response.json({
            tag_name: "v99.0.0",
            assets: [asset(name, fs.statSync(installer).size), asset("SHA256SUMS.txt", 100)],
          });
        }
        if (url === `${base}SHA256SUMS.txt`) return new Response(`${sum}  ${name}\n`);
        if (url === base + name) return new Response(Readable.toWeb(fs.createReadStream(installer)) as ReadableStream);
        throw new Error(`Unexpected request: ${url}`);
      };
    },
    { file, sha256, suffix: windows ? "win-x64.exe" : "linux-amd64.deb" },
  );
}

test("one click replaces the installed app and starts it again", async () => {
  test.skip(!program || !update, "DESKTOP_APP and UPDATE_FILE name no installed app and update");
  test.setTimeout(240_000);
  const dir = mkdtempSync(path.join(tmpdir(), "af-update-"));
  const env: Record<string, string> = { ...(process.env as Record<string, string>) };
  if (!windows) {
    // No one can type a password here, so this stands in for the system's prompt.
    const prompt = path.join(dir, "bin", "pkexec");
    mkdirSync(path.dirname(prompt));
    writeFileSync(prompt, '#!/bin/sh\n[ "$(id -u)" = 0 ] && exec "$@"\nexec sudo "$@"\n');
    chmodSync(prompt, 0o755);
    env.PATH = `${path.dirname(prompt)}:${env.PATH}`;
    env.HOME = path.join(dir, "home");
    env.XDG_CONFIG_HOME = path.join(env.HOME, ".config");
    mkdirSync(env.HOME);
  }
  const launch = () => electron.launch({ executablePath: program!, args: rootArgs, env });

  // The new version starts with the default settings folder, so the stand-in Studio is named there.
  const starts = path.join(dir, "starts.log");
  const first = await launch();
  const settings = path.join(await first.evaluate(({ app }) => app.getPath("userData")), "desktop.json");
  first.process().kill();
  await first.waitForEvent("close").catch(() => undefined);
  mkdirSync(path.dirname(settings), { recursive: true });
  const command = [process.execPath, path.join(import.meta.dirname, "fake-studio.mjs"), starts];
  writeFileSync(settings, JSON.stringify({ command, checkForUpdates: false }));

  const app = await launch();
  await pretendRelease(app, update!, createHash("sha256").update(readFileSync(update!)).digest("hex"));
  const page = await app.firstWindow();
  await expect(page.getByText("Fake Studio")).toBeVisible({ timeout: 40_000 });
  const state = () => page.evaluate(() => (window as unknown as Page).agentForgeDesktop.updates.state());
  expect(await state()).toMatchObject({ phase: "none", version: null });
  await page.evaluate(() => (window as unknown as Page).agentForgeDesktop.updates.check());
  expect(await state()).toMatchObject({ phase: "available", version: "99.0.0" });

  // On Windows the update is this same installer, so a stray file shows that it ran: it empties the folder.
  const stray = path.join(path.dirname(program!), "resources", "stray.txt");
  if (windows) writeFileSync(stray, "");
  const closed = app.waitForEvent("close", { timeout: 120_000 });
  await page.evaluate(() => (window as unknown as Page).agentForgeDesktop.updates.update());
  await closed;

  await expect.poll(() => readFileSync(starts, "utf8"), { timeout: 100_000 }).toBe("started\nstarted\n");
  if (windows) {
    expect(existsSync(stray)).toBe(false);
    execFileSync("taskkill", ["/F", "/T", "/IM", path.basename(program!)]);
  } else {
    expect(execFileSync("dpkg-query", ["-W", "-f", "${Version}", "agent-forge-studio"], { encoding: "utf8" })).toBe("99.0.0");
    execFileSync("pkill", ["-f", `^${program}`]); // Anchored, or it also ends a shell that names it.
  }
});
