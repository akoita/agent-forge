import { numberLines } from "../components/ChangesPane";
import type { ChangeHunk, PromptContext } from "../types/acp";
import type { EditorDiagnostic } from "../types/workspace";
import { problemsText } from "./mentions";

/** What the editor hands the agent actions: the selection, or the cursor's line. */
export interface EditorTarget {
  path: string;
  line: number;
  endLine: number;
  text: string;
  /** Nothing was selected, so the target is the cursor's line. */
  empty: boolean;
}

/** The agent actions on an editor selection (#343). */
export type AgentActionId = "ask" | "explain" | "fix" | "test" | "inlineEdit";

/** An inline diff as the editor draws it: added lines, and removed lines shown after a line. */
export interface InlineDiff {
  added: number[];
  removed: { afterLine: number; lines: string[] }[];
}

function lines(line: number, endLine: number): string {
  return line === endLine ? `line ${line}` : `lines ${line}–${endLine}`;
}

export function targetContext(target: EditorTarget): PromptContext {
  return {
    kind: "selection",
    label: `Selection, ${target.path} ${lines(target.line, target.endLine)}`,
    path: target.path,
    line: target.line,
    endLine: target.endLine,
    text: target.text,
  };
}

/** Problems that touch the target's lines. */
export function problemsIn(target: EditorTarget, diagnostics: EditorDiagnostic[]): EditorDiagnostic[] {
  return diagnostics.filter(
    (d) => d.path === target.path && d.line <= target.endLine && (d.endLine ?? d.line) >= target.line,
  );
}

/** The prompt and context an action sends; `ask` and `inlineEdit` send nothing by themselves. */
export function actionPrompt(
  action: "explain" | "fix" | "test",
  target: EditorTarget,
  diagnostics: EditorDiagnostic[],
): { text: string; context: PromptContext[] } {
  const context = [targetContext(target)];
  if (action === "explain") {
    return {
      text: "Explain what the attached code does, step by step, and point out anything surprising. Do not change files.",
      context,
    };
  }
  if (action === "test") {
    return {
      text: "Write tests for the attached code next to the project's existing tests, run them, and report the result.",
      context,
    };
  }
  const problems = problemsIn(target, diagnostics);
  if (problems.length === 0) {
    return {
      text: "Find and fix the bug in the attached code. Keep the change small and run the checks that cover it.",
      context,
    };
  }
  return {
    text: "Fix the attached problems in the attached code. Keep the change small and run the checks that cover it.",
    context: [...context, { kind: "problems", label: `Problems (${problems.length})`, text: problemsText(problems) }],
  };
}

/** The prompt for an inline edit of the target's lines. */
export function inlineEditPrompt(target: EditorTarget, instruction: string): string {
  return [
    `Edit ${target.path}, ${lines(target.line, target.endLine)}: ${instruction.trim()}`,
    "Change only what this needs and leave the rest of the file as it is. Then run the checks that cover the change.",
  ].join("\n\n");
}

/** Where the hunks' added and removed lines fall in the file as it is now. */
export function inlineDiff(hunks: ChangeHunk[]): InlineDiff {
  const added: number[] = [];
  const removed: InlineDiff["removed"] = [];
  for (const hunk of hunks) {
    let lastNew = hunk.newStart - 1;
    let block: { afterLine: number; lines: string[] } | null = null;
    for (const line of numberLines(hunk)) {
      if (line.kind === "-") {
        if (!block) {
          block = { afterLine: lastNew, lines: [] };
          removed.push(block);
        }
        block.lines.push(line.text);
        continue;
      }
      block = null;
      if (line.newNo !== null) lastNew = line.newNo;
      if (line.kind === "+" && line.newNo !== null) added.push(line.newNo);
    }
  }
  return { added, removed };
}
