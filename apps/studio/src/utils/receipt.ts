import type { HeldFilesContent, PlanCheckResult, PlanCheckRow, TurnReceipt } from "../types/acp";
import { formatDuration } from "./toolSummary";

type Raw = Record<string, unknown>;

const PLAN_STATUSES = ["pending", "in_progress", "completed"];
const CHECK_RESULTS = ["met", "failed", "not_run"];

const num = (raw: Raw, key: string): number => (typeof raw[key] === "number" ? (raw[key] as number) : 0);
const text = (raw: Raw, key: string): string => (typeof raw[key] === "string" ? (raw[key] as string) : "");
const list = (raw: Raw, key: string): Raw[] =>
  Array.isArray(raw[key])
    ? (raw[key] as unknown[]).filter((item): item is Raw => !!item && typeof item === "object")
    : [];

const texts = (value: unknown): string[] =>
  Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];

/** What the list of files leaves out, as in the core's own Markdown (`receipt.py`). */
export const COMMAND_FILES_NOTE = "Files changed by a command are not listed.";

/** The answers that counted, with who gave them; none in a chat nobody else is in. */
function approvalsOf(raw: unknown): TurnReceipt["approvals"] {
  if (!Array.isArray(raw)) return undefined;
  const rows = (raw as Raw[])
    .filter((row) => row && typeof row === "object" && !row.ignored && text(row, "role"))
    .map((row) => ({
      name: text(row, "name"),
      role: text(row, "role"),
      decision: text(row, "decision"),
      category: text(row, "category"),
    }));
  return rows.length > 0 ? rows : undefined;
}

/** Read the receipt from a `session/prompt` result's `_meta.agentForge.receipt`. */
export function parseReceipt(
  meta:
    | {
        runId?: string;
        agentForge?: { receipt?: unknown; protectedChanges?: unknown; sandbox?: unknown; approvals?: unknown };
      }
    | undefined,
): TurnReceipt | null {
  const raw = meta?.agentForge?.receipt;
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const r = raw as Raw;
  const tokens = (r.tokens && typeof r.tokens === "object" ? r.tokens : {}) as Raw;
  const kept = (r.protected && typeof r.protected === "object" ? r.protected : {}) as Raw;
  const verification = r.verification && typeof r.verification === "object" ? (r.verification as Raw) : null;
  return {
    runId: meta?.runId ?? "",
    files: list(r, "files").map((f) => ({
      path: text(f, "path"),
      added: num(f, "added"),
      removed: num(f, "removed"),
      edits: num(f, "edits"),
    })),
    commands: list(r, "commands").map((c) => ({
      command: text(c, "command"),
      exitCode: num(c, "exit_code"),
      durationMs: num(c, "duration_ms"),
    })),
    verification: verification
      ? {
          command: text(verification, "command"),
          passed: verification.passed === true,
          exitCode: typeof verification.exit_code === "number" ? verification.exit_code : null,
          reason: text(verification, "reason"),
          sandbox: sandboxLabel(verification.sandbox),
        }
      : null,
    tokens: { prompt: num(tokens, "prompt"), completion: num(tokens, "completion"), total: num(tokens, "total") },
    costUsd: num(r, "cost_usd"),
    durationSeconds: num(r, "duration_seconds"),
    toolCalls: num(r, "tool_calls"),
    state: text(r, "state"),
    // Receipts kept by earlier versions have the list beside the receipt.
    protectedChanges: texts(kept.changed ?? meta?.agentForge?.protectedChanges),
    heldFiles: list(kept, "held")
      .map((item) => ({
        id: text(item, "id"),
        paths: texts(item.paths),
        count: num(item, "count"),
        repository: item.repository === true,
      }))
      .filter((item) => item.id),
    stuckFiles: texts(kept.stuck),
    hiddenFiles: texts(kept.hidden),
    planChecks: list(r, "plan").map((row) => ({
      id: text(row, "id"),
      title: text(row, "title"),
      check: text(row, "check"),
      status: PLAN_STATUSES.includes(text(row, "status")) ? (text(row, "status") as PlanCheckRow["status"]) : "pending",
      result: CHECK_RESULTS.includes(text(row, "result")) ? (text(row, "result") as PlanCheckResult) : "not_run",
      unproven: row.unproven === true,
    })),
    sandbox: sandboxLabel(meta?.agentForge?.sandbox),
    problems: list(r, "problems")
      .map((p) => ({ kind: text(p, "kind") || "other", detail: text(p, "detail") }))
      .filter((p) => p.detail),
    modelFallback: fallbackOf(r.model_fallback),
    approvals: approvalsOf(meta?.agentForge?.approvals),
  };
}

function fallbackOf(raw: unknown): { from: string; to: string } | undefined {
  if (!raw || typeof raw !== "object") {
    return undefined;
  }
  const to = text(raw as Raw, "to");
  return to ? { from: text(raw as Raw, "from"), to } : undefined;
}

/** "OS sandbox (bubblewrap)" or "Docker container", from `_meta.agentForge.sandbox`. */
function sandboxLabel(raw: unknown): string | undefined {
  if (!raw || typeof raw !== "object") {
    return undefined;
  }
  const label = text(raw as Raw, "label");
  return label || undefined;
}

/** Where the check ran, in the words of the core's own Markdown (`check_sandbox.py`). */
export function checkSandbox(label: string | undefined): string {
  return label ? `in ${label}` : "sandbox not recorded";
}

export function formatReceiptCost(usd: number): string {
  return usd >= 1 ? `$${usd.toFixed(2)}` : `$${usd.toFixed(usd >= 0.01 ? 3 : 4)}`;
}

/** What the Super-Agent's own turn cost, without its threads. */
export function superTurnCost(receipt: TurnReceipt): string {
  // A model without a known price has no cost to show, so say what it used instead.
  const spent = receipt.costUsd > 0 ? formatReceiptCost(receipt.costUsd) : plural(receipt.tokens.total, "token");
  return `This reply: ${spent} · ${formatDuration(receipt.durationSeconds * 1000)}`;
}

function plural(count: number, word: string): string {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

/** One line: files, commands, verification, cost and time. */
export function receiptSummary(receipt: TurnReceipt): string {
  const parts: string[] = [];
  if (receipt.files.length) {
    const added = receipt.files.reduce((sum, f) => sum + f.added, 0);
    const removed = receipt.files.reduce((sum, f) => sum + f.removed, 0);
    parts.push(`${plural(receipt.files.length, "file")} +${added} −${removed}`);
  } else {
    parts.push("no file changes");
  }
  if (receipt.commands.length) {
    const failed = receipt.commands.filter((c) => c.exitCode !== 0).length;
    parts.push(`${plural(receipt.commands.length, "command")}${failed ? ` (${failed} failed)` : ""}`);
  }
  if (receipt.verification) {
    parts.push(receipt.verification.passed ? "verified" : "verification failed");
  }
  if (receipt.problems?.length) {
    parts.push(plural(receipt.problems.length, "problem") + " reported");
  }
  parts.push(formatReceiptCost(receipt.costUsd), formatDuration(receipt.durationSeconds * 1000));
  return parts.join(" · ");
}

const code = (value: string): string => `\`${value.replaceAll("`", "'")}\``;

/** The same lines as the core's own Markdown (`new_protected_files.py`). */
function protectedLines(receipt: TurnReceipt): string[] {
  const names = (paths: string[]): string => paths.map(code).join(", ");
  const lines = (receipt.heldFiles ?? []).map((held) => {
    const more = held.count > held.paths.length ? ` and ${held.count - held.paths.length} more` : "";
    return `Held outside the project: ${names(held.paths)}${more}. Run \`agent-forge held\` to keep or remove them (${held.id}).`;
  });
  if (receipt.stuckFiles?.length) lines.push(`Could not be moved out of the project: ${names(receipt.stuckFiles)}.`);
  if (receipt.protectedChanges?.length) {
    lines.push(`Your editor, git or Agent Forge can run these, and they changed: ${names(receipt.protectedChanges)}.`);
  }
  if (receipt.hiddenFiles?.length) lines.push(`New hidden files or folders: ${names(receipt.hiddenFiles)}.`);
  return lines;
}

/** The receipt as Markdown, for a pull request description. */
export function receiptMarkdown(receipt: TurnReceipt): string {
  const lines = ["## Changes", ""];
  if (receipt.files.length) {
    lines.push("| File | Added | Removed |", "| --- | ---: | ---: |");
    for (const f of receipt.files) {
      lines.push(`| ${code(f.path)} | +${f.added} | −${f.removed} |`);
    }
  } else {
    lines.push("No file was edited with the file tools.");
  }
  if (receipt.commands.length) {
    lines.push("", COMMAND_FILES_NOTE);
    lines.push("", "## Commands run", "");
    for (const c of receipt.commands) {
      const status = c.exitCode === 0 ? "passed" : `exit ${c.exitCode}`;
      lines.push(`- ${code(c.command)}: ${status}, ${formatDuration(c.durationMs)}`);
    }
  }
  const toCheck = protectedLines(receipt);
  if (toCheck.length) {
    lines.push("", "## Files to check", "", ...toCheck.map((line) => `- ${line}`));
  }
  lines.push("", "## Verification", "");
  if (receipt.verification) {
    const v = receipt.verification;
    const reason = v.reason ? `. ${v.reason}` : "";
    lines.push(`- ${code(v.command || "verify")}: ${v.passed ? "passed" : "failed"}${reason}, ${checkSandbox(v.sandbox)}`);
  } else {
    lines.push("Not run in this turn.");
  }
  // Receipts built before plan checks existed have none.
  const planChecks = receipt.planChecks ?? [];
  if (planChecks.length) {
    lines.push("", "## Plan checks", "");
    for (const row of planChecks) {
      const label = row.result === "met" ? "met" : row.result === "failed" ? "not met" : "not run";
      lines.push(`- ${row.title}: ${code(row.check)} ${label}${row.unproven ? " (marked done without proof)" : ""}`);
    }
  }
  const problems = receipt.problems ?? [];
  if (problems.length) {
    lines.push("", "## Problems reported", "");
    for (const p of problems) {
      lines.push(`- ${p.kind}: ${p.detail}`);
    }
  }
  const tokens = receipt.tokens.total.toLocaleString("en-US");
  const where = receipt.sandbox ? ` Commands ran in the ${receipt.sandbox}.` : "";
  lines.push(
    "",
    `Agent Forge turn: ${plural(receipt.toolCalls, "tool call")}, ${tokens} tokens, ` +
      `${formatReceiptCost(receipt.costUsd)}, ${formatDuration(receipt.durationSeconds * 1000)}.${where}`,
  );
  return lines.join("\n");
}

/** What the core's description of held files says, from a question or a request. */
export function heldContent(raw: unknown): HeldFilesContent {
  const value = (raw && typeof raw === "object" ? raw : {}) as { paths?: unknown; content?: unknown; not_shown?: unknown };
  const content = value.content && typeof value.content === "object" ? Object.entries(value.content) : [];
  return {
    paths: Array.isArray(value.paths) ? value.paths.map(String) : [],
    content: Object.fromEntries(content.filter(([, text]) => typeof text === "string")),
    notShown: Array.isArray(value.not_shown) ? value.not_shown.map(String) : [],
  };
}
