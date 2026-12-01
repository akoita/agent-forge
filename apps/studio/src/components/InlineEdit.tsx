import { Check, Loader2, Sparkles, Undo2, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { InlineEditState } from "../state/inlineEdit";
import { formatChord } from "../utils/actions";

const ACCEPT_KEYS = formatChord({ mod: true, key: "Enter" });
const REJECT_KEYS = formatChord({ mod: true, key: "Backspace" });
/** Short forms for the buttons; the full names are in their titles. */
const ACCEPT_SHORT = formatChord({ mod: true, key: "↵" });
const REJECT_SHORT = formatChord({ mod: true, key: "⌫" });

function lines(line: number, endLine: number): string {
  return line === endLine ? `line ${line}` : `lines ${line}–${endLine}`;
}

/** The instruction box an inline edit opens with, and its running state. */
export function InlineEditBox({
  state,
  onSubmit,
  onCancel,
}: {
  state: Extract<InlineEditState, { phase: "prompting" | "running" }>;
  onSubmit: (instruction: string) => void;
  onCancel: () => void;
}) {
  const [text, setText] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);
  const running = state.phase === "running";

  useEffect(() => {
    if (!running) inputRef.current?.focus();
  }, [running]);

  return (
    <form
      className={`inline-edit${running ? " is-running" : ""}`}
      aria-label="Inline edit"
      onSubmit={(ev) => {
        ev.preventDefault();
        if (text.trim()) onSubmit(text);
      }}
    >
      {running ? (
        <Loader2 size={14} className="inline-edit-icon is-spinning" aria-hidden="true" />
      ) : (
        <Sparkles size={14} className="inline-edit-icon" aria-hidden="true" />
      )}
      <input
        ref={inputRef}
        className="inline-edit-input"
        aria-label={`Instruction for ${lines(state.target.line, state.target.endLine)}`}
        placeholder={`Edit ${lines(state.target.line, state.target.endLine)}: describe the change`}
        value={running ? state.instruction : text}
        disabled={running}
        onChange={(ev) => setText(ev.target.value)}
        onKeyDown={(ev) => {
          // Keep editor shortcuts out of the box.
          ev.stopPropagation();
          if (ev.key === "Escape") {
            ev.preventDefault();
            onCancel();
          }
        }}
      />
      <span className="inline-edit-hint">
        {running ? "The agent is editing and checking…" : "Enter to run · Esc to cancel"}
      </span>
      {!running ? (
        <button type="button" className="icon-button" aria-label="Cancel inline edit" onClick={onCancel}>
          <X size={14} aria-hidden="true" />
        </button>
      ) : null}
    </form>
  );
}

/** Accept or reject the inline edit's result, with its verification. */
export function InlineReviewBar({
  state,
  onAccept,
  onReject,
  onOpenChanges,
}: {
  state: Extract<InlineEditState, { phase: "reviewing" }>;
  onAccept: () => void;
  onReject: () => void;
  onOpenChanges: () => void;
}) {
  const check = state.receipt?.verification ?? null;
  return (
    <div className="inline-review" role="group" aria-label="Inline edit result">
      <span className="inline-review-title">{state.instruction}</span>
      <span className={`inline-review-check${check ? (check.passed ? " is-passed" : " is-failed") : ""}`}>
        {check ? (check.passed ? `✓ ${check.command} passed` : `✗ ${check.command} failed`) : "No verification ran"}
      </span>
      {state.otherFiles.length > 0 ? (
        <button type="button" className="btn-ghost" onClick={onOpenChanges}>
          +{state.otherFiles.length} other file{state.otherFiles.length === 1 ? "" : "s"}
        </button>
      ) : null}
      <span className="inline-review-actions">
        <button type="button" className="btn-primary" onClick={onAccept} title={`Accept (${ACCEPT_KEYS})`}>
          <Check size={14} aria-hidden="true" /> Accept <kbd>{ACCEPT_SHORT}</kbd>
        </button>
        <button type="button" className="btn-secondary" onClick={onReject} title={`Reject (${REJECT_KEYS})`}>
          <Undo2 size={14} aria-hidden="true" /> Reject <kbd>{REJECT_SHORT}</kbd>
        </button>
      </span>
    </div>
  );
}
