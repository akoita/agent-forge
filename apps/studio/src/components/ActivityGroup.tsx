import { ChevronDown, ChevronRight } from "lucide-react";
import { memo, useState } from "react";
import type { DiffToolCallContent } from "../types/acp";
import { summarizeSteps } from "../utils/toolSummary";
import { ToolCallCard, type ToolCallEntry } from "./ToolCallCard";

export type ActivityStep = ToolCallEntry | { kind: "thought"; id: string; text: string };

interface ThoughtLineProps {
  text: string;
}

/** A reasoning note: one dim line that opens to the full text. */
export const ThoughtLine = memo(function ThoughtLine({ text }: ThoughtLineProps) {
  const [open, setOpen] = useState(false);
  const firstLine = text.trim().split("\n")[0] ?? "";
  return (
    <div className={`timeline-thought${open ? " open" : ""}`}>
      <button
        type="button"
        className="thought-toggle"
        aria-expanded={open}
        aria-label={open ? "Hide reasoning note" : "Show reasoning note"}
        onClick={() => setOpen((prev) => !prev)}
      >
        <span className="thought-chip">Thinking</span>
        {open ? null : <span className="thought-preview">{firstLine}</span>}
      </button>
      {open ? <div className="timeline-plain thought-text">{text}</div> : null}
    </div>
  );
});

interface ActivityGroupProps {
  steps: ActivityStep[];
  /** True while this is the step the agent is working on now. */
  live: boolean;
  onOpenLocation: (path: string, line: number | null) => void;
  onReviewDiff?: (diff: DiffToolCallContent, entry: ToolCallEntry) => void;
}

/**
 * A run of tool calls and reasoning notes between two messages.
 *
 * It folds into one summary line ("Read 4 files, ran 2 commands") once the
 * agent moves on, and stays open while the agent is still working in it.
 */
export const ActivityGroup = memo(function ActivityGroup({
  steps,
  live,
  onOpenLocation,
  onReviewDiff,
}: ActivityGroupProps) {
  const [userOpen, setUserOpen] = useState<boolean | null>(null);
  const tools = steps.filter((step): step is ToolCallEntry => step.kind === "tool");
  const failed = tools.filter((t) => t.status === "failed").length;
  const running = tools.some((t) => t.status === "in_progress" || t.status === "pending");
  const open = userOpen ?? live;
  const summary = summarizeSteps(tools);

  return (
    <section className={`activity-group${open ? " open" : ""}`} aria-label={`Agent steps: ${summary}`}>
      <button
        type="button"
        className="activity-summary"
        aria-expanded={open}
        onClick={() => setUserOpen(!open)}
      >
        <span className="tool-chevron" aria-hidden="true">
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </span>
        {running ? <span className="activity-spinner" role="img" aria-label="running" /> : null}
        <span className="activity-summary-text">{summary}</span>
        <span className="activity-count">
          {tools.length} {tools.length === 1 ? "step" : "steps"}
        </span>
        {failed > 0 ? <span className="activity-failed">{failed} failed</span> : null}
      </button>
      {open ? (
        <div className="activity-steps">
          {steps.map((step) =>
            step.kind === "thought" ? (
              <ThoughtLine key={step.id} text={step.text} />
            ) : (
              <ToolCallCard
                key={step.id}
                entry={step}
                onOpenLocation={onOpenLocation}
                onReviewDiff={onReviewDiff}
              />
            ),
          )}
        </div>
      ) : null}
    </section>
  );
});
