import type { ToolCallEntry } from "../components/ToolCallCard";
import type { TurnReceipt } from "../types/acp";
import type { VerificationSummary } from "../types/workspace";
import type { TimelineEntry } from "../hooks/useAcpSession";

/** The command the verification panel shows and reruns, with its last result. */
export interface VerificationRun {
  command: string;
  output: string;
  exitCode: number | null;
  durationMs: number | null;
  running: boolean;
}

export interface FailureLocation {
  path: string;
  line: number;
  /** The log line the location came from. */
  text: string;
}

const SANDBOX_ROOT = "/workspace/";
const MAX_LOCATIONS = 20;
/** Paths in installed packages are not the user's code. */
const VENDORED = /(^|\/)(site-packages|dist-packages|node_modules|\.venv|venv|lib\/python\d)/;

function field(raw: unknown, key: string): unknown {
  return raw && typeof raw === "object" ? (raw as Record<string, unknown>)[key] : undefined;
}

function outputOf(entry: ToolCallEntry): string {
  const text = entry.content
    .map((block) => (block.type === "content" ? block.content.text ?? "" : ""))
    .join("");
  return text || entry.liveOutput || String(field(entry.rawOutput, "output") ?? "");
}

/**
 * The command of the latest turn to verify: its last failed command, else its
 * last command. Null when the turn ran none.
 */
export function latestVerificationRun(timeline: TimelineEntry[]): VerificationRun | null {
  let start = 0;
  for (let i = timeline.length - 1; i >= 0; i--) {
    if (timeline[i].kind === "user") {
      start = i;
      break;
    }
  }
  const commands = timeline
    .slice(start)
    .filter(
      (entry): entry is ToolCallEntry =>
        entry.kind === "tool" && entry.toolKind === "execute" && typeof field(entry.rawInput, "command") === "string",
    );
  const chosen = [...commands].reverse().find((c) => c.status === "failed") ?? commands.at(-1);
  if (!chosen) {
    return null;
  }
  const exit = field(chosen.rawOutput, "exit_code");
  const duration = field(chosen.rawOutput, "duration_ms");
  return {
    command: String(field(chosen.rawInput, "command")),
    output: outputOf(chosen),
    exitCode: typeof exit === "number" ? exit : chosen.status === "failed" ? 1 : null,
    durationMs: typeof duration === "number" ? duration : null,
    running: chosen.status === "in_progress" || chosen.status === "pending",
  };
}

const LOCATION_PATTERNS: RegExp[] = [
  // Python traceback: File "tests/test_calc.py", line 12, in test_add
  /File "([^"]+)", line (\d+)/,
  // JS stack frame: at fn (src/calc.test.ts:12:5)
  /\(([^()\s]+\.[A-Za-z]+):(\d+):\d+\)/,
  // pytest, compilers and linters: tests/test_calc.py:12: AssertionError, src/a.ts:3:7 error
  /(?:^|\s)((?:\.{0,2}\/)?[\w@./-]+\.[A-Za-z]{1,5}):(\d+)(?::\d+)?(?::|\s|$)/,
];

function cleanPath(raw: string): string {
  const path = raw.startsWith(SANDBOX_ROOT) ? raw.slice(SANDBOX_ROOT.length) : raw;
  return path.replace(/^\.\//, "");
}

/** File and line references in a test or build log, in order, without duplicates. */
export function findFailureLocations(output: string): FailureLocation[] {
  const found: FailureLocation[] = [];
  const seen = new Set<string>();
  for (const rawLine of output.split("\n")) {
    const line = rawLine.trim();
    for (const pattern of LOCATION_PATTERNS) {
      const match = pattern.exec(line);
      if (!match) {
        continue;
      }
      const path = cleanPath(match[1]);
      const lineNo = Number(match[2]);
      const key = `${path}:${lineNo}`;
      if (!VENDORED.test(path) && lineNo > 0 && !seen.has(key) && !/^https?:/.test(path)) {
        seen.add(key);
        found.push({ path, line: lineNo, text: line });
      }
      break;
    }
    if (found.length >= MAX_LOCATIONS) {
      break;
    }
  }
  return found;
}

/** Names of failing tests reported by pytest, unittest, Jest, Vitest or Go. */
export function findFailingTests(output: string): string[] {
  const tests: string[] = [];
  for (const rawLine of output.split("\n")) {
    const line = rawLine.trim();
    const pytest = /^FAILED (\S+::\S+)/.exec(line);
    const unittest = /^(?:FAIL|ERROR): (\w+) \(([\w.]+)\)/.exec(line);
    const js = /^(?:✕|×|FAIL)\s+(?!\()(.+?)(?:\s+\d+m?s)?$/.exec(line);
    const go = /^--- FAIL: (\S+)/.exec(line);
    const fromUnittest = unittest ? (unittest[2].endsWith(unittest[1]) ? unittest[2] : `${unittest[2]}.${unittest[1]}`) : undefined;
    const name = pytest?.[1] ?? fromUnittest ?? go?.[1] ?? (unittest ? undefined : js?.[1]);
    if (name && !tests.includes(name)) {
      tests.push(name);
    }
  }
  return tests;
}

const FIX_PROMPT_LOG_CHARS = 4000;

/** A prompt asking the agent to fix a failed command, with the end of its log. */
export function fixPrompt(run: VerificationRun): string {
  const log = run.output.length > FIX_PROMPT_LOG_CHARS ? `…${run.output.slice(-FIX_PROMPT_LOG_CHARS)}` : run.output;
  const status = run.exitCode === null ? "failed" : `failed with exit code ${run.exitCode}`;
  return `\`${run.command}\` ${status}:\n\n\`\`\`\n${log.trimEnd()}\n\`\`\`\n\nFind the cause, fix it, and run \`${run.command}\` again to confirm.`;
}

/**
 * The status bar's Verify state after a turn (#453). Only the turn's own check
 * passes or fails it; a turn that changed files and ran no check is "unchecked",
 * whatever its commands returned. A turn that changed nothing, or that handed
 * its work to threads, has nothing to check: each thread shows its own result.
 * A run error or a turn that did not end normally fails it.
 */
export function turnVerification(
  receipt: (Pick<TurnReceipt, "verification"> & Partial<Pick<TurnReceipt, "files">>) | null,
  runErrorTitle: string | null,
  stopReason: string,
): VerificationSummary {
  if (runErrorTitle) return { status: "failed", detail: runErrorTitle };
  if (stopReason !== "end_turn") return { status: "failed", detail: `Turn ended (${stopReason})` };
  const check = receipt?.verification;
  if (check) {
    const what = check.command ? `${check.command} ` : "The check ";
    return check.passed
      ? { status: "passed", detail: `${what}passed` }
      : { status: "failed", detail: `${what}failed${check.reason ? `: ${check.reason}` : ""}` };
  }
  if (!receipt?.files?.length) return { status: "idle", detail: "The turn recorded no file edits" };
  return { status: "unchecked", detail: "The turn changed files, and no separate check ran" };
}
