import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { _electron as electron, type ElectronApplication } from "@playwright/test";

const repo = path.resolve(import.meta.dirname, "../../..");
const agentForge = process.env.AGENT_FORGE_BIN ?? path.join(repo, ".venv/bin/agent-forge");

/** Chromium's sandbox refuses to run as root, as in some containers. CI runs with it on. */
const rootArgs = process.getuid?.() === 0 ? ["--no-sandbox"] : [];

/** The app on a new project that holds `hello.txt`, with its own home and settings. */
export function launchApp(): Promise<ElectronApplication> {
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
  return electron.launch({
    args: [...rootArgs, `--user-data-dir=${userData}`, path.resolve(import.meta.dirname, "..")],
    env: { ...(process.env as Record<string, string>), HOME: home!, NODE_OPTIONS: "" },
  });
}
