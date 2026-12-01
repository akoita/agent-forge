import { useCallback, useState } from "react";
import type { TurnOutcome } from "../hooks/useAcpSession";
import type { ChangeHunk, ChangesResult, PromptContext, TurnReceipt } from "../types/acp";
import { inlineEditPrompt, targetContext, type EditorTarget } from "../utils/inlineEdit";
import type { Notices } from "./notices";

/** Where an inline edit is: asking for the instruction, running, or showing its diff. */
export type InlineEditState =
  | { phase: "idle" }
  | { phase: "prompting"; target: EditorTarget }
  | { phase: "running"; target: EditorTarget; instruction: string }
  | {
      phase: "reviewing";
      target: EditorTarget;
      instruction: string;
      hunks: ChangeHunk[];
      receipt: TurnReceipt | null;
      /** Other files the turn changed, reviewed in the Changes view. */
      otherFiles: string[];
    };

export interface InlineEditOptions {
  notices: Notices;
  promptRunning: boolean;
  submitPrompt: (
    text: string,
    images: never[],
    options: Record<string, never>,
    context: PromptContext[],
  ) => Promise<TurnOutcome | null>;
  loadChanges: () => Promise<ChangesResult | null>;
  review: (hunkIds: string[], accept: boolean) => Promise<boolean>;
  /** Open the Changes view at a file, for staged mode. */
  openChanges: (path: string) => void;
}

/**
 * Inline edit (#343): an instruction typed in the editor runs as an agent
 * turn on the selected lines, and its result comes back as an in-place diff
 * to accept or reject.
 */
export function useInlineEdit({
  notices,
  promptRunning,
  submitPrompt,
  loadChanges,
  review,
  openChanges,
}: InlineEditOptions) {
  const [state, setState] = useState<InlineEditState>({ phase: "idle" });
  const { setStatus } = notices;

  const open = useCallback(
    (target: EditorTarget) => {
      if (promptRunning) {
        setStatus("The agent is busy; inline edit opens when the turn ends");
        return;
      }
      setState({ phase: "prompting", target });
    },
    [promptRunning, setStatus],
  );

  const cancel = useCallback(() => setState({ phase: "idle" }), []);

  const submit = useCallback(
    async (instruction: string) => {
      if (state.phase !== "prompting" || !instruction.trim()) return;
      const { target } = state;
      setState({ phase: "running", target, instruction });
      const outcome = await submitPrompt(inlineEditPrompt(target, instruction), [], {}, [targetContext(target)]);
      if (!outcome || outcome.failed) {
        setStatus("The inline edit did not finish; see the agent panel");
        setState({ phase: "idle" });
        return;
      }
      const changes = await loadChanges();
      if (changes?.staged) {
        setState({ phase: "idle" });
        openChanges(target.path);
        setStatus("Staged mode: review the inline edit in Changes");
        return;
      }
      const files = changes?.files ?? [];
      const hunks = files.find((f) => f.path === target.path)?.hunks ?? [];
      const otherFiles = files
        .filter((f) => f.path !== target.path && f.turn === outcomeTurn(files))
        .map((f) => f.path);
      if (hunks.length === 0) {
        setStatus(`The agent changed nothing in ${target.path}`);
        setState({ phase: "idle" });
        return;
      }
      setState({ phase: "reviewing", target, instruction, hunks, receipt: outcome.receipt, otherFiles });
    },
    [loadChanges, openChanges, setStatus, state, submitPrompt],
  );

  const decide = useCallback(
    async (accept: boolean) => {
      if (state.phase !== "reviewing") return;
      const ids = state.hunks.map((h) => h.id);
      setState({ phase: "idle" });
      await review(ids, accept);
    },
    [review, state],
  );

  return {
    state,
    open,
    cancel,
    submit,
    accept: useCallback(() => decide(true), [decide]),
    reject: useCallback(() => decide(false), [decide]),
  };
}

/** The latest turn that changed any file. */
function outcomeTurn(files: { turn: number }[]): number {
  return files.reduce((max, f) => Math.max(max, f.turn), 0);
}

export type InlineEditStore = ReturnType<typeof useInlineEdit>;
