import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { appendFileSync, createWriteStream, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import { _electron as electron, expect, test, type Page } from "@playwright/test";

/**
 * Follows docs/guide/install.md and first-task.md from the published release to
 * a first fix whose tests pass, and times each step.
 *
 * It installs software on this computer, so it runs only where CI asks for it.
 * The commands come from the guide itself, so a wrong one fails here. What a
 * person does and this cannot: create a key, read, click through the system's
 * warnings, and restart Windows after setting up WSL.
 */
const tag = process.env.RELEASE_TAG;
const LIMIT_MINUTES = 10;
const STUB_PORT = 8790;
const KEY = "scripted-key";
const PROMPT = 'The health check should return 200 with status "ok". Fix it, then run the tests.';

const repo = path.resolve(import.meta.dirname, "../../..");
const system = process.platform;
const windows = system === "win32";
const computer = { win32: "Windows with WSL", darwin: "macOS", linux: "Linux" }[system as string] ?? system;
const guide = readFileSync(path.join(repo, "docs/guide/install.md"), "utf8");

/** The command in the guide's table row that starts with `row`, below `heading`. */
function guideCommand(heading: string, row: string): string {
  const section = guide.split(/^## /m).find((part) => part.startsWith(heading));
  const line = section?.split("\n").find((text) => text.startsWith(`| ${row}`));
  const command = /`(sudo [^`]+)`/.exec(line ?? "")?.[1];
  if (!command) throw new Error(`install.md has no command for "${row}" under "${heading}".`);
  return command;
}

/** The steps the guide links to for Ubuntu's block on the sandbox. */
function appArmorSteps(): string {
  const page = readFileSync(path.join(repo, "docs/getting-started.md"), "utf8");
  const steps = /#### Bubblewrap fails on Ubuntu\n.*?```bash\n(.*?)```/s.exec(page)?.[1];
  if (!steps) throw new Error("getting-started.md has no steps for Bubblewrap on Ubuntu.");
  return steps;
}

/** Run a script in the shell where the agent works: WSL's on Windows. Returns its output. */
function shell(script: string, cwd = homedir()): string {
  // Through stdin, because wsl.exe mangles quotes.
  const wrapped = `set -euo pipefail\n${script}\n`;
  const [file, args] = windows ? ["wsl.exe", ["--cd", "~", "-e", "bash", "-s"]] : ["bash", ["-s"]];
  return execFileSync(file!, args as string[], { cwd, input: wrapped, encoding: "utf8", stdio: ["pipe", "pipe", "inherit"] });
}
/** The guide's command, with a yes to each question that apt asks. */
const answeringYes = (command: string): string => command.split("&&").map((part) => `${part.trim()} < <(yes)`).join("\n");

/** Without this computer's keys and Agent Forge settings, so no real model is ever called. */
function newcomerEnv(): Record<string, string> {
  const kept = Object.entries(process.env).filter(([name]) => !/_KEY$|_TOKEN$|^AGENT_FORGE_/.test(name));
  return Object.fromEntries(kept) as Record<string, string>;
}

async function download(name: string, folder: string): Promise<string> {
  const response = await fetch(`https://github.com/akoita/agent-forge/releases/download/${tag}/${name}`);
  if (!response.ok || !response.body) throw new Error(`${name}: HTTP ${response.status}`);
  const file = path.join(folder, name);
  await pipeline(Readable.fromWeb(response.body as Parameters<typeof Readable.fromWeb>[0]), createWriteStream(file));
  return file;
}

/** Install as the guide says and return the program it put on this computer. */
function install(file: string): string {
  if (windows) {
    execFileSync(file, ["/S"]); // Without the installer's windows, which need a person.
    const programs = path.join(process.env.LOCALAPPDATA!, "Programs");
    const found = readdirSync(programs, { recursive: true, encoding: "utf8" }).find((name) => path.basename(name) === "Agent Forge Studio.exe");
    if (!found) throw new Error(`The installer put no app in ${programs}.`);
    return path.join(programs, found);
  }
  if (system === "darwin") {
    const mount = "/tmp/first-fix-dmg";
    execFileSync("hdiutil", ["attach", "-nobrowse", "-mountpoint", mount, file]);
    execFileSync("cp", ["-R", `${mount}/Agent Forge Studio.app`, "/Applications/"]);
    execFileSync("hdiutil", ["detach", mount]);
    return "/Applications/Agent Forge Studio.app/Contents/MacOS/Agent Forge Studio";
  }
  shell(answeringYes(guideCommand("1. Install the Studio app", "Ubuntu or Debian")), path.dirname(file));
  return "/opt/Agent Forge Studio/agent-forge-studio";
}

function prepareSandbox(): void {
  if (system === "darwin") return; // The guide: nothing to do.
  shell(answeringYes(guideCommand("2. Prepare the sandbox", windows ? "Windows" : "Ubuntu or Debian")));
  const restricted = "/proc/sys/kernel/apparmor_restrict_unprivileged_userns";
  if (!windows && existsSync(restricted) && readFileSync(restricted, "utf8").trim() === "1") shell(appArmorSteps());
}

/** The scripted model runs where Studio does, and Google's address points to it. */
async function startScriptedModel(home: string): Promise<ChildProcess> {
  const config = `[providers.gemini]\nbase_url = "http://127.0.0.1:${STUB_PORT}"\n`;
  const script = readFileSync(path.join(repo, "scripts/quickstart_stub_model.py"), "utf8");
  const files = { ".agent-forge/config.toml": config, "first-fix-model.py": script };
  for (const [name, text] of Object.entries(files)) writeInHome(home, name, text);
  const [file, args] = windows ? ["wsl.exe", ["--cd", "~", "-e", "python3"]] : ["python3", []];
  const model = spawn(file!, [...(args as string[]), "-u", "first-fix-model.py", "--port", String(STUB_PORT)], {
    cwd: windows ? undefined : home,
    stdio: ["ignore", "pipe", "inherit"],
  });
  await new Promise<void>((resolve, reject) => {
    model.stdout!.on("data", (text) => String(text).includes("listening") && resolve());
    model.once("exit", (code) => reject(new Error(`The scripted model stopped (exit code ${code}).`)));
  });
  return model;
}

function writeInHome(home: string, name: string, text: string): void {
  if (windows) {
    shell(`mkdir -p "$(dirname ~/${name})"\nbase64 -d > ~/${name} <<'END'\n${Buffer.from(text).toString("base64")}\nEND`);
    return;
  }
  const file = path.join(home, name);
  mkdirSync(path.dirname(file), { recursive: true });
  writeFileSync(file, text);
}

async function addKey(page: Page): Promise<void> {
  // DIAGNOSTIC (#1002): when each request starts and ends while the key is added.
  const began = performance.now();
  const at = (): string => `${((performance.now() - began) / 1000).toFixed(2)}s`;
  page.on("request", (request) => console.log(`${at()} > ${request.method()} ${new URL(request.url()).pathname}`));
  page.on("requestfinished", (request) => console.log(`${at()} < ${new URL(request.url()).pathname} ${JSON.stringify(request.timing())}`));
  await page.getByRole("button", { name: "Add key", exact: true }).click();
  const keys = page.getByRole("dialog", { name: "API keys" });
  const field = keys.getByLabel("Google Gemini API key");
  // The window opens the field by itself a moment after it shows, so a single look can miss it.
  const row = keys.locator('[data-provider="gemini"]').getByRole("button", { name: "Add key" });
  await expect(async () => {
    if (!(await field.isVisible())) await row.click({ timeout: 1_000 });
    await field.fill(KEY, { timeout: 1_000 });
  }).toPass({ timeout: 30_000 });
  console.log(`${at()} filled`);
  await keys.getByRole("button", { name: "Save", exact: true }).click();
  console.log(`${at()} pressed Save`);
  await expect(keys.getByText(/^Saved\./)).toBeVisible({ timeout: 30_000 });
  console.log(`${at()} shows ${await keys.getByText(/^Saved\./).innerText()}`);
  await keys.getByRole("button", { name: "Done" }).click();
}

async function openFolder(page: Page, home: string, folder: string): Promise<void> {
  await page.getByRole("button", { name: "Open folder", exact: true }).first().click();
  const picker = page.getByRole("dialog", { name: "Open a folder" });
  // On macOS the picker starts in the real home folder, whatever HOME says, so the path is typed.
  // The first listing writes its own folder in the field, so the path is typed once it is there.
  await expect(picker.getByRole("heading", { name: /^Inside / })).toBeVisible();
  if (home) await picker.getByLabel("Folder path").fill(path.join(home, folder));
  else await picker.getByText(`${folder}/`, { exact: true }).click();
  await expect(picker.getByLabel("Folder path")).toHaveValue(new RegExp(`/${folder}$`));
  await picker.getByRole("button", { name: "Open", exact: true }).click();
  await expect(picker).toBeHidden();
}

/** Ask for the fix and wait for a receipt that says the tests ran and passed. */
async function askForFix(page: Page): Promise<void> {
  const prompt = page.locator("textarea").first();
  await prompt.fill(PROMPT);
  await prompt.press("Enter");
  const receipt = page.getByRole("region", { name: "Turn receipt" });
  const allow = page.getByRole("button", { name: "Allow once" });
  await expect(async () => {
    if (await allow.isVisible()) await allow.click();
    await expect(receipt).toBeVisible({ timeout: 500 });
  }).toPass({ timeout: 120_000 });
  await expect(receipt.getByRole("list", { name: "Files changed" })).toContainText("app.py");
  await expect(receipt.getByRole("list", { name: "Commands run" }).getByText(/^ok/)).toBeVisible();
}

test("a newcomer gets from the published release to a first verified fix", async ({}, info) => {
  test.skip(!tag, "RELEASE_TAG names no published release");
  test.setTimeout(30 * 60_000);
  // Not under /tmp, which the agent's sandbox replaces with its own.
  const home = windows ? "" : mkdtempSync(path.join(homedir(), "first-fix-"));
  const downloads = mkdtempSync(path.join(homedir(), "first-fix-download-"));
  const steps: { step: string; minutes: number }[] = [];
  const timed = async <T>(step: string, run: () => T | Promise<T>): Promise<T> => {
    const start = performance.now();
    try {
      return await test.step(step, run);
    } finally {
      steps.push({ step, minutes: (performance.now() - start) / 60_000 });
    }
  };
  let page: Page | undefined;
  let model: ChildProcess | undefined;
  let app: Awaited<ReturnType<typeof electron.launch>> | undefined;
  let passed = false;
  try {
    if (windows) {
      await timed("Set up WSL", () => execFileSync("wsl.exe", ["--install", "-d", "Ubuntu", "--no-launch"], { stdio: "inherit" }));
      // A person's first start asks for a user name and password. This run stays root instead.
      await timed("Open Ubuntu the first time", () => shell("cat /etc/os-release"));
    }
    const suffix = { win32: "win-x64.exe", darwin: "mac-arm64.dmg", linux: "linux-amd64.deb" }[system as string];
    const file = await timed("Download the app", () => download(`agent-forge-studio-${tag!.slice(1)}-${suffix}`, downloads));
    const program = await timed("Install the app", () => install(file));

    // Not steps of the guide: the stand-in for a model, and a small project to fix.
    model = await startScriptedModel(home);
    for (const name of ["app.py", "tests/__init__.py", "tests/test_app.py"]) {
      writeInHome(home, `health-check/${name}`, readFileSync(path.join(repo, "examples/buggy-app", name), "utf8"));
    }

    page = await timed("Open Studio", async () => {
      app = await electron.launch({
        executablePath: program,
        args: process.getuid?.() === 0 ? ["--no-sandbox"] : [],
        env: { ...newcomerEnv(), ...(windows ? {} : { HOME: home, XDG_CONFIG_HOME: path.join(home, ".config") }) },
        timeout: 120_000,
      });
      const window = await app.firstWindow();
      await expect(window.locator("textarea").first()).toBeVisible({ timeout: 5 * 60_000 });
      return window;
    });
    await timed("Prepare the sandbox", prepareSandbox);
    await timed("Add a key", () => addKey(page!));
    await timed("Open a folder", () => openFolder(page!, home, "health-check"));
    await timed("Ask for a fix and see its tests pass", () => askForFix(page!));

    // The receipt is Studio's word. This is the project's.
    const project = windows ? "~/health-check" : `'${path.join(home, "health-check")}'`;
    shell(`cd ${project}\npython3 -m unittest`);
    passed = true;
  } finally {
    await page?.screenshot({ path: info.outputPath("studio.png") }).catch(() => undefined);
    await app?.close().catch(() => undefined);
    model?.kill();
    report(steps, passed);
  }
  if (system === "linux") expect(total(steps), `minutes to a first verified fix on ${computer}`).toBeLessThan(LIMIT_MINUTES);
});

const total = (steps: { minutes: number }[]): number => steps.reduce((sum, { minutes }) => sum + minutes, 0);

/** Show the minutes in the log, and on the run's page in GitHub Actions. */
function report(steps: { step: string; minutes: number }[], passed: boolean): void {
  const rows = steps.map(({ step, minutes }) => `| ${step} | ${minutes.toFixed(2)} |`);
  const result = passed ? "The fix was made and its tests passed." : `**Stopped at: ${steps.at(-1)?.step ?? "the start"}.**`;
  const text = [
    `### First verified fix with ${tag} on ${computer}: ${total(steps).toFixed(1)} minutes`,
    "",
    result,
    "",
    "| Step | Minutes |",
    "| --- | ---: |",
    ...rows,
    "",
  ].join("\n");
  console.log(text);
  if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, `${text}\n`);
}
