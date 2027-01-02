import { useEffect, useRef } from "react";
import { AlertTriangle, CheckCheck, FileDiff, Loader2, Undo2 } from "lucide-react";
import type { SuperThread, ThreadBatch, ThreadFolder } from "../types/workspace";

const ICON = 14;

/**
 * The finished threads that one Apply can bring in. With a GitHub remote, work
 * lands through pull requests instead, so there are none.
 */
export function threadsToApply(threads: SuperThread[], folder: ThreadFolder | null | undefined): SuperThread[] {
  if (!folder || folder.remote === "github") return [];
  return threads.filter(
    (t) =>
      (t.status === "ready" || t.status === "conflict") && !t.live && Boolean(t.branch) && !t.pr_url && !t.swarm_id,
  );
}

/** "3 threads finished, 2 checked": what Apply all brings in, and how much of it a check proved. */
export function batchSentence(threads: SuperThread[]): string {
  const checked = threads.filter((t) => t.checked).length;
  const finished = threads.length === 1 ? "1 thread finished" : `${threads.length} threads finished`;
  if (checked === threads.length) return `${finished}, ${threads.length === 1 ? "checked" : "all checked"}`;
  return `${finished}, ${checked === 0 ? "not checked" : `${checked} checked`}`;
}

interface ThreadBatchBarProps {
  /** Threads that Apply all would bring in. */
  ready: SuperThread[];
  batch?: ThreadBatch | null;
  /** The threads the last Apply brought in, to look at again. */
  applied?: SuperThread[];
  busy: boolean;
  onApply?: (threadIds: string[], skipCheck?: boolean) => void;
  onReview?: (threads: SuperThread[]) => void;
  onUndo?: () => void;
}

/** Whether the bar has something to say, so an otherwise empty update still shows it. */
export function hasBatchBar({ ready, batch, onApply }: Pick<ThreadBatchBarProps, "ready" | "batch" | "onApply">): boolean {
  return Boolean(onApply) && (ready.length > 0 || batch?.state === "working" || Boolean(batch?.can_undo));
}

/** One line that applies every finished thread to your files, follows the check, and undoes it. */
export function ThreadBatchBar({ ready, batch, applied = [], busy, onApply, onReview, onUndo }: ThreadBatchBarProps) {
  const rootRef = useRef<HTMLDivElement>(null);
  const state = batch?.state;
  const lastState = useRef(state);
  useEffect(() => {
    // The outcome can be taller than the progress line it replaces: keep it on screen.
    if (lastState.current === "working" && state !== "working") rootRef.current?.scrollIntoView?.({ block: "nearest" });
    lastState.current = state;
  }, [state]);
  if (!onApply || !hasBatchBar({ ready, batch, onApply })) return null;
  if (batch?.state === "working") {
    return (
      <div className="thread-batch" role="status">
        <Loader2 size={ICON} className="super-spin" aria-hidden="true" />
        <span className="thread-batch-text">{batch.detail}</span>
      </div>
    );
  }
  const readyIds = new Set(ready.map((t) => t.id));
  // A failure stays only while the threads it was about still wait.
  const failed = batch?.state === "failed" && batch.thread_ids.some((id) => readyIds.has(id)) ? batch : null;
  const retryIds = failed ? failed.thread_ids.filter((id) => readyIds.has(id)) : [];
  return (
    <div className="thread-batches" ref={rootRef}>
      {batch?.can_undo ? (
        <div className="thread-batch" role="status">
          <CheckCheck size={ICON} className="tone-success" aria-hidden="true" />
          <span className="thread-batch-text">{batch.detail}</span>
          {onReview && applied.length > 0 ? (
            <button type="button" className="super-btn" disabled={busy} onClick={() => onReview(applied)}>
              <FileDiff size={ICON} /> See changes
            </button>
          ) : null}
          {onUndo ? (
            <button
              type="button"
              className="super-btn"
              disabled={busy}
              title="Take these changes out of your files again. Edits you made since stay."
              onClick={onUndo}
            >
              <Undo2 size={ICON} /> Undo
            </button>
          ) : null}
        </div>
      ) : null}
      {failed ? (
        <div className="thread-batch thread-batch-failed" role="alert">
          <AlertTriangle size={ICON} aria-hidden="true" />
          <div className="thread-batch-text">
            <span>{failed.detail}</span>
            {failed.output ? (
              <details className="thread-check-output">
                <summary>Check output</summary>
                <pre>{failed.output}</pre>
              </details>
            ) : null}
          </div>
          {failed.check_failed ? (
            <button
              type="button"
              className="super-btn"
              disabled={busy}
              title="Write the changes into your files although the check failed. You can undo it."
              onClick={() => onApply(retryIds, true)}
            >
              Apply anyway
            </button>
          ) : null}
        </div>
      ) : null}
      {ready.length > 0 ? (
        <div className="thread-batch">
          <span className="thread-batch-text">{batchSentence(ready)}</span>
          {onReview ? (
            <button type="button" className="super-btn" disabled={busy} onClick={() => onReview(ready)}>
              <FileDiff size={ICON} /> Review
            </button>
          ) : null}
          <button
            type="button"
            className="super-btn super-btn-primary"
            disabled={busy}
            title="Combine these changes with your files, check the result once, then add them as uncommitted edits."
            onClick={() => onApply(ready.map((t) => t.id))}
          >
            <CheckCheck size={ICON} /> {ready.length === 1 ? "Apply" : "Apply all"}
          </button>
        </div>
      ) : null}
    </div>
  );
}
