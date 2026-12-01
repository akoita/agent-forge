import type { ChangedFile, PromptContext, TurnReceipt } from "../types/acp";
import type { EditorDiagnostic, TreeEntry, WorkspaceSymbol } from "../types/workspace";
import { fuzzyMatchScore } from "./fuzzy";
import { numberLines } from "../components/ChangesPane";
import { receiptMarkdown } from "./receipt";

export type { WorkspaceSymbol };

/** Captured text is cut to this many characters so one mention cannot flood the prompt. */
export const MAX_CONTEXT_CHARS = 20_000;
/** Lines of terminal output a mention takes, from the end. */
export const TERMINAL_LINES = 200;

/** Identity of a mention, so the same thing is not attached twice. */
export function contextKey(ctx: PromptContext): string {
  return [ctx.kind, ctx.path ?? "", ctx.line ?? "", ctx.endLine ?? "", ctx.detail ?? ""].join("\0");
}

function clip(text: string): string {
  return text.length > MAX_CONTEXT_CHARS
    ? `${text.slice(0, MAX_CONTEXT_CHARS)}\n… (cut at ${MAX_CONTEXT_CHARS} characters)`
    : text;
}

function fileUri(root: string, path: string): string {
  const base = root.replace(/\/+$/, "");
  const encoded = path
    .split("/")
    .map((part) => encodeURIComponent(part))
    .join("/");
  return `file://${base}/${encoded}`;
}

function lineFragment(line?: number, endLine?: number): string {
  if (!line) return "";
  return endLine && endLine !== line ? `#L${line}-L${endLine}` : `#L${line}`;
}

/** ACP content blocks for the attached context, sent after the prompt text. */
export function contextBlocks(context: PromptContext[], root: string): Array<Record<string, unknown>> {
  return context.map((ctx) => {
    switch (ctx.kind) {
      case "file":
        return { type: "resource_link", uri: fileUri(root, ctx.path ?? ""), name: ctx.path ?? ctx.label };
      case "folder":
        return {
          type: "resource_link",
          uri: `${fileUri(root, (ctx.path ?? "").replace(/\/$/, ""))}/`,
          name: `${ctx.path}/`,
        };
      case "symbol":
        return {
          type: "resource_link",
          uri: `${fileUri(root, ctx.path ?? "")}${lineFragment(ctx.line)}`,
          name: ctx.label,
          ...(ctx.detail ? { description: ctx.detail } : {}),
        };
      case "selection":
        return {
          type: "resource",
          resource: {
            uri: `${fileUri(root, ctx.path ?? "")}${lineFragment(ctx.line, ctx.endLine)}`,
            mimeType: "text/plain",
            text: clip(ctx.text ?? ""),
          },
        };
      default:
        return {
          type: "resource",
          resource: {
            uri: `agentforge:${ctx.kind}${ctx.kind === "receipt" && ctx.detail ? `/${ctx.detail}` : ""}`,
            mimeType: "text/plain",
            text: clip(ctx.text ?? ""),
          },
        };
    }
  });
}

/** Problems as `path:line:col severity message` lines. */
export function problemsText(diagnostics: EditorDiagnostic[]): string {
  return diagnostics
    .map((d) => `${d.path}:${d.line}:${d.column ?? 1} ${d.severity} ${d.message}${d.source ? ` (${d.source})` : ""}`)
    .join("\n");
}

/** The unreviewed hunks of some files as a unified diff. */
export function changesDiff(files: ChangedFile[]): string {
  const out: string[] = [];
  for (const file of files) {
    out.push(`--- a/${file.path}`, `+++ b/${file.path}`);
    if (file.binary) {
      out.push(`Binary file ${file.status}`);
      continue;
    }
    for (const hunk of file.hunks) {
      out.push(`@@ -${hunk.oldStart},${hunk.oldLines} +${hunk.newStart},${hunk.newLines} @@`);
      for (const line of numberLines(hunk)) out.push(`${line.kind}${line.text}`);
    }
  }
  return out.join("\n");
}

function linesLabel(line: number, endLine: number): string {
  return line === endLine ? `line ${line}` : `lines ${line}–${endLine}`;
}

export interface MentionSourcesInput {
  selection: { path: string; line: number; endLine: number; text: string } | null;
  terminalText: string;
  diagnostics: EditorDiagnostic[];
  changes: ChangedFile[];
  receipts: { turn: number; receipt: TurnReceipt }[];
}

/** The context items besides files and symbols that can be attached now. */
export function contextCandidates(input: MentionSourcesInput): PromptContext[] {
  const items: PromptContext[] = [];
  const { selection } = input;
  if (selection && selection.text.trim()) {
    items.push({
      kind: "selection",
      label: `Selection, ${selection.path} ${linesLabel(selection.line, selection.endLine)}`,
      path: selection.path,
      line: selection.line,
      endLine: selection.endLine,
      text: selection.text,
    });
  }
  const terminal = input.terminalText.trimEnd();
  if (terminal) {
    items.push({ kind: "terminal", label: "Terminal output", text: terminal });
  }
  if (input.diagnostics.length > 0) {
    const n = input.diagnostics.length;
    items.push({ kind: "problems", label: `Problems (${n})`, text: problemsText(input.diagnostics) });
  }
  if (input.changes.length > 0) {
    const n = input.changes.length;
    items.push({
      kind: "changes",
      label: `Changes not reviewed (${n} file${n === 1 ? "" : "s"})`,
      text: changesDiff(input.changes),
    });
  }
  for (const { turn, receipt } of [...input.receipts].reverse()) {
    items.push({
      kind: "receipt",
      label: `Receipt of turn ${turn}`,
      detail: String(turn),
      text: receiptMarkdown(receipt),
    });
  }
  return items;
}

/** Files and folders as mentions. */
export function entryMention(entry: TreeEntry): PromptContext {
  return entry.kind === "directory"
    ? { kind: "folder", label: `${entry.path}/`, path: entry.path }
    : { kind: "file", label: entry.path, path: entry.path };
}

export function symbolMention(sym: WorkspaceSymbol): PromptContext {
  const name = sym.parent ? `${sym.parent}.${sym.name}` : sym.name;
  return { kind: "symbol", label: name, path: sym.path, line: sym.line, detail: sym.signature };
}

/** Where a mention points, shown beside its label in the picker. */
export function mentionDetail(ctx: PromptContext): string {
  switch (ctx.kind) {
    case "symbol":
      return `${ctx.path}:${ctx.line}`;
    case "folder":
      return "Folder";
    case "file":
      return "File";
    case "selection":
      return "Editor selection";
    case "terminal":
      return `Last ${TERMINAL_LINES} lines`;
    case "problems":
      return "Errors and warnings";
    case "changes":
      return "Diff";
    case "receipt":
      return "Files, commands, verification";
  }
}

/**
 * Mentions matching `query`, best first. With no query, the live context
 * comes first, then files.
 */
export function rankMentions(
  query: string,
  context: PromptContext[],
  entries: TreeEntry[],
  symbols: WorkspaceSymbol[],
  limit: number,
): PromptContext[] {
  const q = query.trim();
  if (!q) {
    const files = entries.filter((e) => e.kind === "file").map(entryMention);
    return [...context, ...files].slice(0, limit);
  }
  const scored: { ctx: PromptContext; score: number }[] = [];
  const add = (ctx: PromptContext, target: string, bonus = 0) => {
    const score = fuzzyMatchScore(q, target);
    if (score >= 0) scored.push({ ctx, score: score + bonus });
  };
  // Live context ranks a little above files of the same score, symbols a little below.
  for (const ctx of context) add(ctx, ctx.label, 5);
  for (const entry of entries) add(entryMention(entry), entry.path);
  for (const sym of symbols) add(symbolMention(sym), sym.parent ? `${sym.parent}.${sym.name}` : sym.name, -2);
  scored.sort((a, b) => b.score - a.score || a.ctx.label.localeCompare(b.ctx.label));
  const seen = new Set<string>();
  const out: PromptContext[] = [];
  for (const { ctx } of scored) {
    const key = contextKey(ctx);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(ctx);
    if (out.length >= limit) break;
  }
  return out;
}

/**
 * Attached context as plain text, for a receiver that takes text only, such
 * as a message to a thread: paths become `@path:lines`, captured text a block.
 */
export function contextAsText(context: PromptContext[]): string {
  const parts = context.map((ctx) => {
    if (ctx.text) return `${ctx.label}:\n\`\`\`\n${ctx.text}\n\`\`\``;
    if (!ctx.path) return ctx.label;
    const lines = ctx.line ? `:${ctx.line}${ctx.endLine && ctx.endLine !== ctx.line ? `-${ctx.endLine}` : ""}` : "";
    return `@${ctx.path}${lines}`;
  });
  return parts.join("\n");
}
