import { spawn } from "node:child_process";
import { createReadStream, existsSync, readdirSync } from "node:fs";
import path from "node:path";
import { pipeline } from "node:stream/promises";
import { defaultCommand, STUDIO_ARGS, type LaunchCommand } from "./command.js";

/** Agent Forge as the installer ships it: a Python with every package in it. */
export interface Runtime {
  /** Unpack it if this computer needs that, and return the command that starts Studio. */
  prepare(run?: Runner): Promise<LaunchCommand>;
}

/** Run a program to its end, with a file as its input; resolves with its exit code and error output. */
export type Runner = (command: LaunchCommand, input?: string) => Promise<{ code: number | null; output: string }>;

const ARCHIVE = /^runtime-([0-9a-z.]+-[0-9a-f]{12})\.tar\.gz$/;
/** Relative to the WSL home folder. Only this app writes here. */
const WSL_FOLDER = ".local/share/agent-forge-desktop";
// -I and -B: use the shipped packages only, and leave the installed files alone.
const start = (python: string): string => `exec ${python} -I -B -m agent_forge.cli ${STUDIO_ARGS}`;
const quote = (text: string): string => `'${text.replaceAll("'", "'\\''")}'`;

/** The runtime in the app's resources; null when the app runs from a checkout. */
export function shippedRuntime(
  resources: string,
  platform: NodeJS.Platform,
  env: NodeJS.ProcessEnv,
): Runtime | null {
  if (platform !== "win32") {
    const python = path.join(resources, "runtime", "bin", "python3");
    if (!existsSync(python)) return null;
    return { prepare: async () => ({ ...defaultCommand(platform, env), args: ["-lc", start(quote(python))] }) };
  }
  const archive = existsSync(resources) ? readdirSync(resources).find((name) => ARCHIVE.test(name)) : undefined;
  if (!archive) return null;
  const id = ARCHIVE.exec(archive)![1]!;
  return { prepare: (run = runToEnd) => prepareInWsl(path.join(resources, archive), id, run) };
}

/**
 * Agent Forge runs in WSL, so the Linux runtime is unpacked there once per
 * version. It goes in through stdin, which also works when WSL mounts no
 * Windows drives. No double quotes in the scripts: wsl.exe mangles them.
 */
async function prepareInWsl(archive: string, id: string, run: Runner): Promise<LaunchCommand> {
  const wsl = (...args: string[]): LaunchCommand => ({ file: "wsl.exe", args: ["--cd", "~", "-e", ...args] });
  const python = `${WSL_FOLDER}/${id}/bin/python3`;
  if ((await run(wsl("test", "-x", python))).code !== 0) {
    const partial = `${WSL_FOLDER}/partial`;
    const unpack = [
      `rm -rf ${WSL_FOLDER}`, // Older versions, or an unpacking that was cut short.
      `mkdir -p ${partial}`,
      `tar -xzf - -C ${partial}`,
      `mv ${partial} ${WSL_FOLDER}/${id}`,
    ].join(" && ");
    const { code, output } = await run(wsl("bash", "-c", unpack), archive);
    if (code !== 0) throw new Error(`Could not set up Agent Forge in WSL (exit code ${code}).\n\n${output.trim()}`);
  }
  return wsl("bash", "-lc", start(`~/${python}`));
}

const runToEnd: Runner = (command, input) =>
  new Promise((resolve, reject) => {
    const child = spawn(command.file, command.args, {
      stdio: "pipe",
      windowsHide: true,
      env: { ...process.env, WSL_UTF8: "1" }, // Otherwise wsl.exe reports its errors in UTF-16.
    });
    let output = "";
    const remember = (text: string): void => void (output = (output + text).slice(-4_000));
    child.stdout.setEncoding("utf8").on("data", remember);
    child.stderr.setEncoding("utf8").on("data", remember);
    child.once("error", (error) => reject(new Error(`Could not run ${command.file}: ${error.message}`)));
    child.once("close", (code) => resolve({ code, output }));
    if (input === undefined) child.stdin.end();
    // The exit code tells when the program stopped reading early.
    else pipeline(createReadStream(input), child.stdin).catch(() => undefined);
  });
