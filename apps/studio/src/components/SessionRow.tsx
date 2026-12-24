import {
  CircleAlert,
  CircleCheck,
  CircleDot,
  CircleSlash,
  Ellipsis,
  GitBranch,
  GitCompareArrows,
  GitFork,
  Loader2,
  Pencil,
  type LucideIcon,
} from "lucide-react";
import type { SessionInfo } from "../types/acp";
import { TurnMenu, type TurnMenuProps } from "./RewindMenu";

/** What a session shows in the list: live state first, then how its last turn ended. */
export type SessionStatus = "working" | "waiting" | "verified" | "failed" | "done" | "stopped" | "new";

const STATUS: Record<SessionStatus, { label: string; icon: LucideIcon }> = {
  working: { label: "Working", icon: Loader2 },
  waiting: { label: "Needs you", icon: CircleAlert },
  verified: { label: "Verified", icon: CircleCheck },
  failed: { label: "Failed", icon: CircleAlert },
  done: { label: "Done", icon: CircleDot },
  stopped: { label: "Stopped", icon: CircleSlash },
  new: { label: "New", icon: CircleDot },
};

/** The status a session shows, from live state and the bridge's record. */
export function sessionStatus(info: SessionInfo, working: boolean, waiting: boolean): SessionStatus {
  if (waiting) return "waiting";
  if (working) return "working";
  const outcome = info._meta?.outcome;
  return outcome ? outcome : "new";
}

/** "just now", "5 min ago", "3 h ago", "2 d ago", or the date. */
export function relativeTime(iso: string | null | undefined, now: number = Date.now()): string {
  if (!iso) return "";
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return "";
  const minutes = Math.floor((now - then) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.floor(hours / 24);
  if (days < 7) return `${days} d ago`;
  return new Date(then).toLocaleDateString();
}

interface SessionRowProps {
  info: SessionInfo;
  title: string;
  status: SessionStatus;
  active: boolean;
  /** Switching to it is off while a turn runs. */
  locked: boolean;
  /** Its turn runs or waits for you: it cannot be put away, moved or deleted. */
  busy: boolean;
  /** Title of the session it was forked from. */
  forkedFrom?: string;
  /** It has a folder of its own, which moves or goes with it. */
  ownFolder: boolean;
  onSelect: () => void;
  onCompare?: () => void;
  onRename?: () => void;
  onArchive?: (archived: boolean) => void;
  onDelete?: () => void;
  onMove?: () => void;
}

/** One session in the list: open it, rename it, or act on it from its menu. */
export function SessionRow({
  info,
  title,
  status,
  active,
  locked,
  busy,
  forkedFrom,
  ownFolder,
  onSelect,
  onCompare,
  onRename,
  onArchive,
  onDelete,
  onMove,
}: SessionRowProps) {
  const { label, icon: Icon } = STATUS[status];
  const branch = info._meta?.worktreeBranch;
  const turns = info._meta?.turnCount ?? 0;
  const archived = Boolean(info._meta?.archived);
  const choices: TurnMenuProps["choices"] = [];
  if (onMove) {
    choices.push({
      key: "move",
      title: "Move to a project",
      detail: "Carry on in a project folder, with the files made here.",
      run: onMove,
    });
  }
  if (onArchive) {
    choices.push({
      key: "archive",
      title: archived ? "Restore" : "Archive",
      detail: archived ? "Back to the list." : "Out of the list. Nothing is deleted.",
      run: () => onArchive(!archived),
    });
  }
  if (onDelete) {
    choices.push({
      key: "delete",
      title: "Delete",
      detail: ownFolder ? "Remove its messages and its files for good." : "Remove its messages for good.",
      run: onDelete,
    });
  }
  return (
    <li className={`session-row${active ? " is-active" : ""}`}>
      <button
        type="button"
        className="session-item"
        data-session={info.sessionId}
        aria-current={active ? "true" : undefined}
        disabled={locked}
        title={locked ? "Wait for the turn to finish" : title}
        onClick={() => {
          if (!active) onSelect();
        }}
        onDoubleClick={onRename}
        onKeyDown={(ev) => {
          if (ev.key === "F2") {
            ev.preventDefault();
            onRename?.();
          }
        }}
      >
        <span className="session-item-title">
          {forkedFrom ? (
            <GitFork size={12} className="session-fork-icon" aria-label={`Forked from ${forkedFrom}`} />
          ) : null}
          <span className="session-item-name">{title}</span>
        </span>{" "}
        <span className="session-item-meta">
          <span className={`session-status status-${status}`}>
            <Icon size={12} aria-hidden="true" className={status === "working" ? "spin" : undefined} />
            {label}
          </span>{" "}
          <span className="session-item-when">
            {turns > 0 ? `${turns} turn${turns === 1 ? "" : "s"} · ` : ""}
            {relativeTime(info.updatedAt)}
          </span>
        </span>{" "}
        {branch ? (
          <span className="session-item-branch" title={`Works on ${branch}, in its own worktree`}>
            <GitBranch size={11} aria-hidden="true" />
            <span>{branch.replace(/^agent-forge\/session\//, "")}</span>
          </span>
        ) : null}
      </button>
      {onCompare ? (
        <button
          type="button"
          className="btn-ghost session-icon-btn session-rename-btn"
          aria-label={`Compare ${title} with the open session`}
          title="Compare with the open session"
          onClick={onCompare}
        >
          <GitCompareArrows size={12} aria-hidden="true" />
        </button>
      ) : null}
      {onRename ? (
        <button
          type="button"
          className="btn-ghost session-icon-btn session-rename-btn"
          aria-label={`Rename ${title}`}
          title="Rename (F2)"
          onClick={onRename}
        >
          <Pencil size={12} aria-hidden="true" />
        </button>
      ) : null}
      {choices.length > 0 ? (
        <TurnMenu
          label="More"
          icon={Ellipsis}
          iconOnly
          menuLabel={`More for ${title}`}
          title={busy ? "Wait for the turn to finish" : ownFolder ? "Move, archive or delete" : "Archive or delete"}
          disabled={busy}
          choices={choices}
          triggerClass="btn-ghost session-icon-btn session-rename-btn"
        />
      ) : null}
    </li>
  );
}

interface DeleteQuestionProps {
  title: string;
  ownFolder: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}

/** Takes the place of a session's row until the user confirms, or keeps it. */
export function DeleteQuestion({ title, ownFolder, onCancel, onConfirm }: DeleteQuestionProps) {
  return (
    <li className="session-row session-delete">
      <div
        role="group"
        aria-label={`Delete ${title}?`}
        onKeyDown={(ev) => {
          if (ev.key === "Escape") onCancel();
        }}
      >
        <p>
          <strong className="session-delete-title">Delete “{title}”?</strong>{" "}
          {ownFolder
            ? "Its messages and its files are removed for good."
            : "Its messages are removed for good. Your project's files stay."}
        </p>
        <span className="session-delete-actions">
          <button type="button" className="btn-secondary" autoFocus onClick={onCancel}>
            Keep
          </button>
          <button type="button" className="btn-danger" onClick={onConfirm}>
            Delete
          </button>
        </span>
      </div>
    </li>
  );
}
