import { spawn, type ChildProcess } from "node:child_process";
import type { LaunchCommand } from "./command.js";

const READY_EVENT = "agent-forge-studio-ready";
const LOOPBACK = new Set(["127.0.0.1", "localhost", "[::1]"]);
const MAX_LOG = 8_000;

export interface StudioAddress {
  origin: string;
  /** Holds the bridge token in its fragment: never log or show it. */
  connectUrl: string;
}

/** Parse the bridge's ready line; null for any other output, such as a shell greeting. */
export function parseReadyLine(line: string): StudioAddress | null {
  let data: unknown;
  try {
    data = JSON.parse(line);
  } catch {
    return null;
  }
  if (typeof data !== "object" || data === null) return null;
  const { event, connect_url: connectUrl } = data as Record<string, unknown>;
  if (event !== READY_EVENT || typeof connectUrl !== "string") return null;
  const url = new URL(connectUrl);
  if (url.protocol !== "http:" || !LOOPBACK.has(url.hostname)) {
    throw new Error("Studio reported an address outside this computer.");
  }
  return { origin: url.origin, connectUrl };
}

/**
 * Wait until this computer can reach Studio. On Windows, a port opened in WSL
 * answers about a second after Studio says it is ready.
 */
export async function waitUntilReachable(origin: string, timeoutMs = 20_000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    try {
      const response = await fetch(`${origin}/healthz`, { signal: AbortSignal.timeout(2_000) });
      await response.body?.cancel();
      if (response.ok) return;
    } catch {
      // Not reachable yet.
    }
    if (Date.now() >= deadline) {
      throw new Error(`Studio started, but this computer cannot reach it at ${origin}.`);
    }
    await new Promise((done) => setTimeout(done, 100));
  }
}

/** How many agent turns and threads Studio runs now, over every project and window. */
export async function runningAgents({ origin, connectUrl }: StudioAddress): Promise<number> {
  const token = new URLSearchParams(new URL(connectUrl).hash.slice(1)).get("token") ?? "";
  const response = await fetch(`${origin}/activity`, {
    headers: { authorization: `Bearer ${token}` },
    signal: AbortSignal.timeout(10_000),
  }).catch(() => null);
  const { running } = (response?.ok ? await response.json() : {}) as { running?: unknown };
  if (typeof running !== "number") throw new Error("Studio did not say whether an agent is running.");
  return running;
}

/** One running `agent-forge studio`. It stops when its stdin closes. */
export class StudioBridge {
  private child: ChildProcess | null = null;
  private log = "";
  private exited: Promise<void> = Promise.resolve();

  constructor(
    private readonly onExit: (log: string) => void,
    private readonly reachable: (origin: string) => Promise<void> = waitUntilReachable,
  ) {}

  start(command: LaunchCommand, cwd: string, timeoutMs = 180_000): Promise<StudioAddress> {
    return new Promise((resolve, reject) => {
      const child = spawn(command.file, command.args, {
        cwd,
        stdio: "pipe",
        windowsHide: true,
        env: { ...process.env, WSL_UTF8: "1" }, // Otherwise wsl.exe reports its errors in UTF-16.
      });
      this.child = child;
      let found = false;
      let ready = false;
      let pending = "";
      const fail = (message: string): void => {
        clearTimeout(timer);
        reject(new Error(this.log ? `${message}\n\n${this.log.trim()}` : message));
      };
      const timer = setTimeout(() => {
        fail("Studio did not start in time.");
        void this.stop();
      }, timeoutMs);

      this.exited = new Promise((done) => {
        child.once("error", (error) => {
          this.child = null;
          fail(`Could not run ${command.file}: ${error.message}`);
          done();
        });
        child.once("close", (code) => {
          const stopping = this.child === null;
          this.child = null;
          if (!ready) fail(`Studio stopped before it was ready (exit code ${code}).`);
          else if (!stopping) this.onExit(this.log.trim());
          done();
        });
      });
      child.stdin.on("error", () => undefined); // The process may be gone already.
      child.stderr.setEncoding("utf8").on("data", (text: string) => this.remember(text));
      child.stdout.setEncoding("utf8").on("data", (text: string) => {
        if (found) return;
        const lines = (pending + text).split(/\r?\n/);
        pending = lines.pop() ?? "";
        for (const line of lines) {
          try {
            const address = parseReadyLine(line);
            if (!address) {
              this.remember(`${line}\n`);
              continue;
            }
            found = true;
            this.reachable(address.origin).then(
              () => {
                if (this.child !== child) return; // It stopped meanwhile, which "close" reports.
                ready = true;
                clearTimeout(timer);
                resolve(address);
              },
              (error: Error) => {
                fail(error.message);
                void this.stop();
              },
            );
          } catch (error) {
            fail((error as Error).message);
            void this.stop();
          }
          return;
        }
      });
    });
  }

  /** Close stdin so Studio shuts its sandboxes down, and kill it if it does not. */
  async stop(graceMs = 10_000): Promise<void> {
    const child = this.child;
    if (!child) return;
    this.child = null;
    child.stdin?.end();
    const timer = setTimeout(() => child.kill("SIGKILL"), graceMs);
    await this.exited;
    clearTimeout(timer);
  }

  private remember(text: string): void {
    this.log = (this.log + text).slice(-MAX_LOG);
  }
}
