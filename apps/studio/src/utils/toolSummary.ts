import type { DiffToolCallContent } from "../types/acp";
import type { ToolCallEntry } from "../components/ToolCallCard";

/** One line of a rendered diff. */
export interface DiffLine {
  type: "add" | "remove" | "context" | "gap";
  text: string;
}

export interface LineDiff {
  lines: DiffLine[];
  added: number;
  removed: number;
  hunks: number;
}

const CONTEXT_LINES = 2;
// Above this many line pairs, skip the LCS and diff the changed middle as a block.
const LCS_CELL_LIMIT = 250_000;

function splitLines(text: string): string[] {
  if (!text) {
    return [];
  }
  const lines = text.split("\n");
  if (lines[lines.length - 1] === "") {
    lines.pop();
  }
  return lines;
}

function rawOps(a: string[], b: string[]): DiffLine[] {
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) {
    start += 1;
  }
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA -= 1;
    endB -= 1;
  }
  const head = a.slice(0, start).map((text): DiffLine => ({ type: "context", text }));
  const tail = a.slice(endA).map((text): DiffLine => ({ type: "context", text }));
  const midA = a.slice(start, endA);
  const midB = b.slice(start, endB);
  const middle: DiffLine[] = [];
  if (midA.length * midB.length > LCS_CELL_LIMIT) {
    middle.push(...midA.map((text): DiffLine => ({ type: "remove", text })));
    middle.push(...midB.map((text): DiffLine => ({ type: "add", text })));
    return [...head, ...middle, ...tail];
  }
  // Longest common subsequence over the changed middle.
  const n = midA.length;
  const m = midB.length;
  const table: Uint32Array[] = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      table[i][j] =
        midA[i] === midB[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
    }
  }
  let i = 0;
  let j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && midA[i] === midB[j]) {
      middle.push({ type: "context", text: midA[i] });
      i += 1;
      j += 1;
    } else if (j < m && (i >= n || table[i][j + 1] >= table[i + 1][j])) {
      middle.push({ type: "add", text: midB[j] });
      j += 1;
    } else {
      middle.push({ type: "remove", text: midA[i] });
      i += 1;
    }
  }
  return [...head, ...middle, ...tail];
}

/** Line diff of an edit with a little context around each hunk. */
export function lineDiff(oldText: string | null | undefined, newText: string): LineDiff {
  const ops = rawOps(splitLines(oldText ?? ""), splitLines(newText));
  const keep = new Array<boolean>(ops.length).fill(false);
  let added = 0;
  let removed = 0;
  let hunks = 0;
  let inHunk = false;
  ops.forEach((op, idx) => {
    if (op.type === "context") {
      inHunk = false;
      return;
    }
    if (op.type === "add") {
      added += 1;
    } else {
      removed += 1;
    }
    if (!inHunk) {
      hunks += 1;
      inHunk = true;
    }
    for (let k = Math.max(0, idx - CONTEXT_LINES); k <= Math.min(ops.length - 1, idx + CONTEXT_LINES); k += 1) {
      keep[k] = true;
    }
  });
  const lines: DiffLine[] = [];
  let skipped = false;
  ops.forEach((op, idx) => {
    if (keep[idx]) {
      if (skipped && lines.length > 0) {
        lines.push({ type: "gap", text: "" });
      }
      skipped = false;
      lines.push(op);
    } else {
      skipped = true;
    }
  });
  return { lines, added, removed, hunks };
}

function inputField(entry: ToolCallEntry, ...keys: string[]): string {
  const input = entry.rawInput;
  if (!input || typeof input !== "object") {
    return "";
  }
  for (const key of keys) {
    const value = (input as Record<string, unknown>)[key];
    if (typeof value === "string" && value.trim()) {
      return value.trim();
    }
  }
  return "";
}

/** The tool's own name, without the code-mode marker. */
export function toolName(entry: ToolCallEntry): string {
  return entry.title.replace(/^\[code-mode\]\s*/, "");
}

export function diffsOf(entry: ToolCallEntry): DiffToolCallContent[] {
  return entry.content.filter((block): block is DiffToolCallContent => block.type === "diff");
}

/** Added and removed line counts over every diff of a call. */
export function changeCounts(entry: ToolCallEntry): { added: number; removed: number } {
  let added = 0;
  let removed = 0;
  for (const diff of diffsOf(entry)) {
    const counts = lineDiff(diff.oldText, diff.newText);
    added += counts.added;
    removed += counts.removed;
  }
  return { added, removed };
}

function baseName(path: string): string {
  const parts = path.replace(/\/+$/, "").split("/");
  return parts[parts.length - 1] || path;
}

export function displayPath(path: string): string {
  return path.replace(/^\/workspace\//, "");
}

/** The shell command a call runs, if it runs one. */
export function commandOf(entry: ToolCallEntry): string {
  return inputField(entry, "command", "cmd");
}

/** The connected service or MCP server a call goes to, and the tool in plain words. */
export function serviceCall(entry: ToolCallEntry): { service: string; action: string } | null {
  const found = /^(mcp|cli)__(.+?)__(.+)$/.exec(toolName(entry));
  if (found?.[1] === "cli") {
    const args = (entry.rawInput as { args?: unknown } | undefined)?.args;
    return { service: found[2], action: Array.isArray(args) ? args.join(" ") : found[3] };
  }
  return found ? { service: found[2], action: found[3].replaceAll("_", " ") } : null;
}

export interface Headline {
  verb: string;
  /** The object of the verb: a command, a path, a pattern, or a URL. */
  subject: string;
  /** True when ``subject`` is code (a command or a pattern). */
  code: boolean;
}

/** What a step did, in words: "Ran `npm test`", "Read src/app.py". */
export function headline(entry: ToolCallEntry): Headline {
  const running = entry.status === "in_progress" || entry.status === "pending";
  const name = toolName(entry);
  const call = serviceCall(entry);
  if (call) {
    return { verb: running ? "Using" : "Used", subject: `${call.service}: ${call.action}`, code: false };
  }
  if (name === "start_thread") {
    return { verb: running ? "Starting a thread:" : "Started a thread:", subject: inputField(entry, "title"), code: false };
  }
  if (name === "update_plan") {
    return { verb: running ? "Writing" : "Wrote", subject: "the plan", code: false };
  }
  const path = displayPath(inputField(entry, "path", "file_path") || entry.locations[0]?.path || "");
  switch (entry.toolKind) {
    case "execute": {
      const command = commandOf(entry);
      if (command) {
        return { verb: running ? "Running" : "Ran", subject: command, code: true };
      }
      break;
    }
    case "read":
      if (path) {
        return { verb: running ? "Reading" : "Read", subject: path, code: false };
      }
      break;
    case "edit": {
      const diffPaths = diffsOf(entry).map((d) => displayPath(d.path));
      const target = path || diffPaths[0] || "";
      const many = new Set(diffPaths).size > 1;
      if (many) {
        return { verb: running ? "Editing" : "Edited", subject: `${new Set(diffPaths).size} files`, code: false };
      }
      if (target) {
        return { verb: running ? "Editing" : "Edited", subject: target, code: false };
      }
      break;
    }
    case "search": {
      const pattern = inputField(entry, "pattern", "query", "regex");
      if (pattern) {
        return { verb: running ? "Searching" : "Searched", subject: pattern, code: true };
      }
      if (path || name === "list_directory") {
        return { verb: running ? "Listing" : "Listed", subject: path || ".", code: false };
      }
      break;
    }
    case "fetch": {
      const url = inputField(entry, "url");
      if (url) {
        return { verb: running ? "Fetching" : "Fetched", subject: url, code: false };
      }
      break;
    }
    default:
      break;
  }
  return { verb: "", subject: entry.title, code: false };
}

function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

/** One line for a run of steps: "Read 4 files, ran 2 commands, edited app.py +12 −3". */
export function summarizeSteps(all: ToolCallEntry[]): string {
  const services = new Set(all.map((e) => serviceCall(e)?.service).filter(Boolean));
  const planned = all.some((e) => toolName(e) === "update_plan");
  const entries = all.filter((e) => !serviceCall(e) && toolName(e) !== "update_plan");
  const reads = entries.filter((e) => e.toolKind === "read").length;
  const runs = entries.filter((e) => e.toolKind === "execute").length;
  const searches = entries.filter((e) => e.toolKind === "search").length;
  const fetches = entries.filter((e) => e.toolKind === "fetch").length;
  const edits = entries.filter((e) => e.toolKind === "edit");
  const threads = entries.filter((e) => toolName(e) === "start_thread").length;
  const others = entries.length - reads - runs - searches - fetches - edits.length - threads;
  const parts: string[] = [];
  if (reads) parts.push(`read ${plural(reads, "file", "files")}`);
  if (searches) parts.push(`searched ${plural(searches, "time", "times")}`);
  if (runs) parts.push(`ran ${plural(runs, "command", "commands")}`);
  if (edits.length) {
    const files = new Set<string>();
    let added = 0;
    let removed = 0;
    for (const edit of edits) {
      const paths = diffsOf(edit).map((d) => displayPath(d.path));
      const fallback = headline(edit).subject;
      (paths.length > 0 ? paths : [fallback]).forEach((p) => files.add(p));
      const counts = changeCounts(edit);
      added += counts.added;
      removed += counts.removed;
    }
    const what = files.size === 1 ? baseName([...files][0]) : plural(files.size, "file", "files");
    const delta = added || removed ? ` +${added} −${removed}` : "";
    parts.push(`edited ${what}${delta}`);
  }
  if (fetches) parts.push(`fetched ${plural(fetches, "page", "pages")}`);
  if (planned) parts.push("wrote the plan");
  if (threads) parts.push(`started ${plural(threads, "thread", "threads")}`);
  if (services.size) parts.push(`used ${[...services].join(" and ")}`);
  if (others) parts.push(plural(others, "other step", "other steps"));
  const text = parts.join(", ");
  return text ? text[0].toUpperCase() + text.slice(1) : "No steps";
}

/** Seconds as "0.4s", "12s" or "3m 05s". */
export function formatDuration(ms: number): string {
  if (ms < 10_000) {
    return `${(ms / 1000).toFixed(1)}s`;
  }
  const seconds = Math.round(ms / 1000);
  if (seconds < 60) {
    return `${seconds}s`;
  }
  return `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, "0")}s`;
}
