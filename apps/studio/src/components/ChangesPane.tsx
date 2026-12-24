import { Check, FileCode, GitBranch, GitMerge, Undo2, X } from "lucide-react";
import { type KeyboardEvent, useEffect, useMemo, useRef, useState } from "react";
import type { ChangedFile, ChangeHunk } from "../types/acp";

interface ChangesPaneProps {
  files: ChangedFile[];
  turns: { turn: number; prompt: string }[];
  loading: boolean;
  busy: boolean;
  /** Scroll to this file's first hunk when it changes. */
  focusPath: string | null;
  onReview: (hunkIds: string[], accept: boolean) => void;
  onOpenFile: (path: string, line: number) => void;
  onClose: () => void;
  /** The agent works in a scratch copy until hunks are accepted. */
  staged?: boolean;
  /** Where the copy is, shown while staged. */
  workDir?: string;
  /** Switch modes; absent when the bridge cannot stage. */
  onSetStaged?: (enabled: boolean, discard?: boolean) => void;
  /** The session works on its own branch in a worktree (#345). */
  worktree?: WorktreeMerge | null;
}

/** A worktree session's branch and how to merge it into the user's branch. */
export interface WorktreeMerge {
  branch: string;
  merging: boolean;
  /** Absent when the bridge cannot merge. */
  onMerge?: () => void;
  /** Why the last merge waited, with the files involved. */
  blocked?: { detail: string; files: string[] } | null;
}

interface TurnGroup {
  turn: number;
  prompt: string;
  files: ChangedFile[];
}

interface NumberedLine {
  kind: " " | "-" | "+";
  text: string;
  oldNo: number | null;
  newNo: number | null;
}

/** Old and new line numbers for each displayed line of a hunk. */
export function numberLines(hunk: ChangeHunk): NumberedLine[] {
  let lead = 0;
  while (lead < hunk.lines.length && hunk.lines[lead].kind === " ") lead += 1;
  let oldNo = hunk.oldStart - lead;
  let newNo = hunk.newStart - lead;
  return hunk.lines.map((line) => {
    const numbered: NumberedLine = {
      ...line,
      oldNo: line.kind === "+" ? null : oldNo,
      newNo: line.kind === "-" ? null : newNo,
    };
    if (line.kind !== "+") oldNo += 1;
    if (line.kind !== "-") newNo += 1;
    return numbered;
  });
}

/** Files grouped under the turn that changed them, newest turn first. */
export function groupByTurn(files: ChangedFile[], turns: { turn: number; prompt: string }[]): TurnGroup[] {
  const prompts = new Map(turns.map((t) => [t.turn, t.prompt]));
  const groups = new Map<number, TurnGroup>();
  for (const file of [...files].sort((a, b) => a.path.localeCompare(b.path))) {
    const group = groups.get(file.turn) ?? { turn: file.turn, prompt: prompts.get(file.turn) ?? "", files: [] };
    group.files.push(file);
    groups.set(file.turn, group);
  }
  return [...groups.values()].sort((a, b) => (b.turn || -1) - (a.turn || -1));
}

const STATUS_LABEL: Record<ChangedFile["status"], string> = { added: "new", modified: "edited", deleted: "deleted" };

/**
 * The agent's changes not reviewed yet, by turn, file and hunk. Accept marks
 * a hunk reviewed; Reject reverses it in the folder. `j`/`k` walk the hunks,
 * `a` accepts and `r` rejects the selected one.
 */
export function ChangesPane({
  files,
  turns,
  loading,
  busy,
  focusPath,
  onReview,
  onOpenFile,
  onClose,
  staged = false,
  workDir = "",
  onSetStaged,
  worktree = null,
}: ChangesPaneProps) {
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const groups = useMemo(() => groupByTurn(files, turns), [files, turns]);
  const order = useMemo(
    () => groups.flatMap((g) => g.files.flatMap((f) => f.hunks.map((h) => ({ file: f, hunk: h })))),
    [groups],
  );
  const [selected, setSelected] = useState(0);
  const hunkRefs = useRef(new Map<string, HTMLElement>());
  const current = order[Math.min(selected, order.length - 1)];

  // Keep the selection in range as hunks are accepted or rejected.
  useEffect(() => {
    if (selected >= order.length && order.length > 0) setSelected(order.length - 1);
  }, [order.length, selected]);

  useEffect(() => {
    if (!focusPath) return;
    const index = order.findIndex((item) => item.file.path === focusPath);
    if (index >= 0) setSelected(index);
    // Only when the requested file changes, not on every reload.
  }, [focusPath]);

  useEffect(() => {
    if (current) hunkRefs.current.get(current.hunk.id)?.scrollIntoView?.({ block: "nearest" });
  }, [current]);

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.target instanceof HTMLButtonElement && event.key === "Enter") return;
    if (event.ctrlKey || event.metaKey || event.altKey || !current) return;
    const step = (delta: number) => {
      event.preventDefault();
      setSelected((i) => Math.max(0, Math.min(order.length - 1, i + delta)));
    };
    switch (event.key) {
      case "j":
      case "ArrowDown":
        step(1);
        break;
      case "k":
      case "ArrowUp":
        step(-1);
        break;
      case "a":
        event.preventDefault();
        if (!busy) onReview([current.hunk.id], true);
        break;
      case "r":
        event.preventDefault();
        if (!busy) onReview([current.hunk.id], false);
        break;
      case "Escape":
        onClose();
        break;
    }
  };

  const allIds = order.map((item) => item.hunk.id);

  return (
    <section className="changes-pane" aria-label="Changes to review">
      <header className="changes-header">
        <div className="changes-title">
          <h2>Changes</h2>
          <span className="changes-count">
            {loading && order.length === 0
              ? "Loading…"
              : order.length === 0
                ? "Nothing to review"
                : `${order.length} to review in ${files.length} file${files.length === 1 ? "" : "s"}`}
          </span>
        </div>
        {onSetStaged && !worktree ? (
          <div className="changes-mode-switch" role="radiogroup" aria-label="Where the agent writes">
            <button
              type="button"
              role="radio"
              aria-checked={!staged}
              className={staged ? "" : "is-active"}
              disabled={busy}
              onClick={() => {
                if (!staged) return;
                if (order.length > 0) setConfirmDiscard(true);
                else onSetStaged(false);
              }}
            >
              Live
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={staged}
              className={staged ? "is-active" : ""}
              disabled={busy}
              onClick={() => {
                setConfirmDiscard(false);
                if (!staged) onSetStaged(true);
              }}
            >
              Staged
            </button>
          </div>
        ) : null}
        <div className="changes-actions">
          {allIds.length > 0 ? (
            <button
              type="button"
              className="btn-secondary"
              disabled={busy}
              onClick={() => onReview(allIds, true)}
            >
              <Check size={14} aria-hidden="true" /> Accept all
            </button>
          ) : null}
          <button type="button" className="icon-button" aria-label="Close changes" onClick={onClose}>
            <X size={16} aria-hidden="true" />
          </button>
        </div>
      </header>
      {worktree ? (
        <div className="changes-mode changes-worktree">
          <p className="changes-mode-help">
            <GitBranch size={14} aria-hidden="true" /> This session works on its own branch{" "}
            <code>{worktree.branch}</code>, in a separate worktree. Your folder does not change until you merge.
            Reject undoes a change on the branch.
          </p>
          {worktree.onMerge ? (
            <button
              type="button"
              className="btn-primary changes-merge"
              disabled={busy || worktree.merging}
              onClick={worktree.onMerge}
            >
              <GitMerge size={14} aria-hidden="true" />
              {worktree.merging ? "Merging…" : "Merge into your branch"}
            </button>
          ) : null}
          {worktree.blocked ? (
            <div className="changes-mode-confirm" role="alert">
              <span>{worktree.blocked.detail}</span>
            </div>
          ) : null}
        </div>
      ) : onSetStaged && confirmDiscard ? (
        <div className="changes-mode">
          {confirmDiscard ? (
            <div className="changes-mode-confirm" role="alert">
              <span>
                {order.length} staged change{order.length === 1 ? " is" : "s are"} not in your folder yet. Switching to
                Live discards {order.length === 1 ? "it" : "them"}.
              </span>
              <button
                type="button"
                className="btn-danger"
                onClick={() => {
                  setConfirmDiscard(false);
                  onSetStaged(false, true);
                }}
              >
                Discard and switch
              </button>
              <button type="button" className="btn-secondary" onClick={() => setConfirmDiscard(false)}>
                Keep staging
              </button>
            </div>
          ) : null}
        </div>
      ) : null}

      <div
        className="changes-body"
        tabIndex={0}
        aria-label="Hunks to review"
        onKeyDown={onKeyDown}
      >
        {/* Help scrolls away with the list, so it never takes a bar of its own. */}
        {onSetStaged && !worktree ? (
          <>
          <p className="changes-mode-help">
            {staged
              ? "The agent works in a copy of the folder, and its servers run from the copy. Accept writes a change into your folder; Reject drops it from the copy."
              : "The agent writes straight into your folder. Accept marks a change reviewed; Reject undoes it."}
          </p>
          {staged && workDir ? (
            <p className="changes-mode-path" title={workDir}>
              Copy: <code>{workDir}</code>
            </p>
          ) : null}
          </>
        ) : null}
        {order.length > 0 ? (
      <p className="changes-keys" aria-hidden="true">
        <kbd>j</kbd> <kbd>k</kbd> move · <kbd>a</kbd> accept · <kbd>r</kbd> reject
      </p>
        ) : null}
        {order.length === 0 && !loading ? (
          <div className="changes-empty">
            <Check size={20} aria-hidden="true" />
            <p>
              {staged
                ? "Nothing staged. The agent's next changes wait here before they reach your folder."
                : "Nothing to review. When the agent edits a file, each change shows here for you to accept or reject."}
            </p>
          </div>
        ) : null}
        {groups.map((group) => (
          <div key={group.turn} className="changes-turn">
            <h3 className="changes-turn-title">
              {group.turn ? `Turn ${group.turn}` : "Not from a tool call"}
              {group.prompt ? <span className="changes-turn-prompt">{group.prompt}</span> : null}
            </h3>
            {group.files.map((file) => (
              <article key={file.path} className="changes-file">
                <header className="changes-file-header">
                  <button
                    type="button"
                    className="changes-file-path"
                    title="Open the file"
                    onClick={() => onOpenFile(file.path, file.hunks[0]?.newStart ?? 1)}
                  >
                    <FileCode size={14} aria-hidden="true" />
                    {file.path}
                  </button>
                  <span className={`changes-file-status is-${file.status}`}>{STATUS_LABEL[file.status]}</span>
                  {file.hunks.length > 1 ? (
                    <span className="changes-file-actions">
                      <button
                        type="button"
                        className="btn-ghost"
                        disabled={busy}
                        onClick={() => onReview(file.hunks.map((h) => h.id), true)}
                      >
                        Accept file
                      </button>
                      <button
                        type="button"
                        className="btn-ghost"
                        disabled={busy}
                        onClick={() => onReview(file.hunks.map((h) => h.id), false)}
                      >
                        Reject file
                      </button>
                    </span>
                  ) : null}
                </header>
                {file.hunks.map((hunk) => {
                  const isSelected = current?.hunk.id === hunk.id;
                  return (
                    <div
                      key={hunk.id}
                      id={`hunk-${hunk.id}`}
                      ref={(el) => {
                        if (el) hunkRefs.current.set(hunk.id, el);
                        else hunkRefs.current.delete(hunk.id);
                      }}
                      className={`changes-hunk${isSelected ? " is-selected" : ""}`}
                      aria-current={isSelected ? "true" : undefined}
                      onClick={() => setSelected(order.findIndex((item) => item.hunk.id === hunk.id))}
                    >
                      <div className="changes-hunk-bar">
                        <span className="changes-hunk-range">
                          {file.binary
                            ? "Binary file"
                            : hunk.newLines === 1
                              ? `Line ${hunk.newStart}`
                              : hunk.newLines
                                ? `Lines ${hunk.newStart}–${hunk.newStart + hunk.newLines - 1}`
                                : `Removed at line ${hunk.newStart}`}
                        </span>
                        <button
                          type="button"
                          className="btn-ghost changes-accept"
                          disabled={busy}
                          onClick={(event) => {
                            event.stopPropagation();
                            onReview([hunk.id], true);
                          }}
                        >
                          <Check size={14} aria-hidden="true" /> Accept
                        </button>
                        <button
                          type="button"
                          className="btn-ghost changes-reject"
                          disabled={busy}
                          onClick={(event) => {
                            event.stopPropagation();
                            onReview([hunk.id], false);
                          }}
                        >
                          <Undo2 size={14} aria-hidden="true" /> Reject
                        </button>
                      </div>
                      {file.binary ? null : (
                        <pre className="changes-lines">
                          {numberLines(hunk).map((line, idx) => (
                            <div key={idx} className={`changes-line is-${lineClass(line.kind)}`}>
                              <span className="changes-no">{line.oldNo ?? ""}</span>
                              <span className="changes-no">{line.newNo ?? ""}</span>
                              <span className="changes-sign" aria-hidden="true">
                                {line.kind}
                              </span>
                              <code>{line.text || " "}</code>
                            </div>
                          ))}
                        </pre>
                      )}
                    </div>
                  );
                })}
              </article>
            ))}
          </div>
        ))}
      </div>
    </section>
  );
}

function lineClass(kind: " " | "-" | "+"): string {
  return kind === "+" ? "added" : kind === "-" ? "removed" : "context";
}
