import {
  Bell,
  BellOff,
  CircleAlert,
  CircleCheck,
  CircleDot,
  CircleSlash,
  GitBranch,
  GitBranchPlus,
  GitCompareArrows,
  GitFork,
  Loader2,
  Pencil,
  Plus,
  Search,
  X,
  type LucideIcon,
} from "lucide-react";
import { useMemo, useRef, useState } from "react";
import type { SessionInfo } from "../types/acp";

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

export interface SessionNotifications {
  /** The browser can show notifications at all. */
  supported: boolean;
  enabled: boolean;
  /** The browser refused; the user must allow it in site settings. */
  blocked: boolean;
  onToggle: () => void;
}

interface SessionSidebarProps {
  sessions: SessionInfo[];
  activeSessionId: string | null;
  /** Sessions with a turn running. */
  workingSessionIds: string[];
  /** Sessions with an approval waiting. */
  waitingSessionIds: string[];
  connected: boolean;
  /** Switching is off while a turn runs. */
  switchDisabled?: boolean;
  onSelect: (sessionId: string) => void;
  onNew: () => void;
  /** Start a session on its own branch and worktree; absent outside a git repository. */
  onNewWorktree?: () => void;
  /** Compare a session's receipts with the open one. */
  onCompare?: (sessionId: string) => void;
  /** Absent when the bridge cannot rename. */
  onRename?: (sessionId: string, title: string) => Promise<boolean> | boolean;
  notifications?: SessionNotifications;
  onClose: () => void;
}

/**
 * The folder's sessions, newest first: title, status and last activity, with
 * search and rename. Forks show the session they came from.
 */
export function SessionSidebar({
  sessions,
  activeSessionId,
  workingSessionIds,
  waitingSessionIds,
  connected,
  switchDisabled = false,
  onSelect,
  onNew,
  onNewWorktree,
  onCompare,
  onRename,
  notifications,
  onClose,
}: SessionSidebarProps) {
  const [query, setQuery] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const listRef = useRef<HTMLUListElement>(null);
  const titles = useMemo(
    () => new Map(sessions.map((s) => [s.sessionId, s.title || "Untitled session"])),
    [sessions],
  );
  const needle = query.trim().toLowerCase();
  const shown = needle
    ? sessions.filter((s) => (s.title || "Untitled session").toLowerCase().includes(needle))
    : sessions;
  const waiting = new Set(waitingSessionIds);
  const working = new Set(workingSessionIds);

  const startRename = (info: SessionInfo) => {
    if (!onRename) return;
    setEditing(info.sessionId);
    setDraft(info.title || "");
  };
  const finishRename = async (sessionId: string, save: boolean) => {
    const title = draft.trim();
    setEditing(null);
    if (save && onRename && title && title !== titles.get(sessionId)) {
      await onRename(sessionId, title);
    }
    listRef.current?.querySelector<HTMLButtonElement>(`[data-session="${sessionId}"]`)?.focus();
  };

  const NotifyIcon = notifications?.enabled ? Bell : BellOff;
  const notifyTitle = !notifications
    ? ""
    : notifications.blocked
      ? "The browser blocks notifications for Studio. Allow them in the site settings."
      : notifications.enabled
        ? "Notifications on: you hear when a turn ends or needs you while Studio is in the background. Click to turn off."
        : "Notify me when a turn ends or needs me while Studio is in the background";

  return (
    <aside className="studio-sidebar session-sidebar" aria-label="Sessions">
      <div className="panel-header session-sidebar-head">
        <span>Sessions</span>
        <span className="session-sidebar-tools">
          {notifications?.supported ? (
            <button
              type="button"
              className="btn-ghost session-icon-btn"
              aria-label={notifications.enabled ? "Turn notifications off" : "Turn notifications on"}
              aria-pressed={notifications.enabled}
              title={notifyTitle}
              disabled={notifications.blocked}
              onClick={notifications.onToggle}
            >
              <NotifyIcon size={14} aria-hidden="true" />
            </button>
          ) : null}
          <button
            type="button"
            className="btn-ghost session-icon-btn"
            aria-label="New session"
            title={switchDisabled ? "Wait for the turn to finish" : "New session"}
            disabled={!connected || switchDisabled}
            onClick={onNew}
          >
            <Plus size={14} aria-hidden="true" />
          </button>
          {onNewWorktree ? (
            <button
              type="button"
              className="btn-ghost session-icon-btn"
              aria-label="New session in its own worktree"
              title="New session on its own branch, in a separate worktree, so it can run beside the others"
              disabled={!connected || switchDisabled}
              onClick={onNewWorktree}
            >
              <GitBranchPlus size={14} aria-hidden="true" />
            </button>
          ) : null}
          <button
            type="button"
            className="btn-ghost session-icon-btn"
            aria-label="Close sessions"
            title="Close sessions"
            onClick={onClose}
          >
            <X size={14} aria-hidden="true" />
          </button>
        </span>
      </div>
      <div className="session-search">
        <Search size={14} aria-hidden="true" className="session-search-icon" />
        <input
          type="search"
          className="token-input session-search-input"
          placeholder="Search sessions"
          aria-label="Search sessions"
          value={query}
          onChange={(ev) => setQuery(ev.target.value)}
          onKeyDown={(ev) => {
            if (ev.key === "ArrowDown") {
              ev.preventDefault();
              listRef.current?.querySelector<HTMLButtonElement>(".session-item")?.focus();
            }
          }}
        />
      </div>
      {!connected ? (
        <div className="empty-hint">Connect to Agent Forge to see your sessions.</div>
      ) : sessions.length === 0 ? (
        <div className="session-empty">
          <p>No sessions in this folder yet.</p>
          <button type="button" className="btn-secondary" onClick={onNew} disabled={switchDisabled}>
            Start a session
          </button>
        </div>
      ) : shown.length === 0 ? (
        <div className="empty-hint">No session matches “{query.trim()}”.</div>
      ) : (
        <ul
          className="session-list"
          ref={listRef}
          aria-label="Sessions in this folder"
          onKeyDown={(ev) => {
            if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
            const items = [...(listRef.current?.querySelectorAll<HTMLButtonElement>(".session-item") ?? [])];
            const at = items.indexOf(document.activeElement as HTMLButtonElement);
            if (at < 0) return;
            ev.preventDefault();
            items[Math.max(0, Math.min(items.length - 1, at + (ev.key === "ArrowDown" ? 1 : -1)))]?.focus();
          }}
        >
          {shown.map((info) => {
            const active = info.sessionId === activeSessionId;
            const status = sessionStatus(info, working.has(info.sessionId), waiting.has(info.sessionId));
            const branch = info._meta?.worktreeBranch;
            const { label, icon: Icon } = STATUS[status];
            const title = titles.get(info.sessionId) ?? "Untitled session";
            const parent = info._meta?.forkedFrom;
            const turns = info._meta?.turnCount ?? 0;
            const when = relativeTime(info.updatedAt);
            if (editing === info.sessionId) {
              return (
                <li key={info.sessionId} className="session-row is-editing">
                  <input
                    className="token-input session-rename-input"
                    aria-label={`Rename ${title}`}
                    value={draft}
                    maxLength={120}
                    autoFocus
                    onChange={(ev) => setDraft(ev.target.value)}
                    onBlur={() => void finishRename(info.sessionId, true)}
                    onKeyDown={(ev) => {
                      if (ev.key === "Enter") {
                        ev.preventDefault();
                        void finishRename(info.sessionId, true);
                      } else if (ev.key === "Escape") {
                        ev.preventDefault();
                        void finishRename(info.sessionId, false);
                      }
                    }}
                  />
                </li>
              );
            }
            return (
              <li key={info.sessionId} className={`session-row${active ? " is-active" : ""}`}>
                <button
                  type="button"
                  className="session-item"
                  data-session={info.sessionId}
                  aria-current={active ? "true" : undefined}
                  disabled={switchDisabled && !active}
                  title={switchDisabled && !active ? "Wait for the turn to finish" : title}
                  onClick={() => {
                    if (!active) onSelect(info.sessionId);
                  }}
                  onDoubleClick={() => startRename(info)}
                  onKeyDown={(ev) => {
                    if (ev.key === "F2") {
                      ev.preventDefault();
                      startRename(info);
                    }
                  }}
                >
                  <span className="session-item-title">
                    {parent ? (
                      <GitFork
                        size={12}
                        className="session-fork-icon"
                        aria-label={`Forked from ${titles.get(parent) ?? "another session"}`}
                      />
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
                      {when}
                    </span>
                  </span>{" "}
                  {branch ? (
                    <span className="session-item-branch" title={`Works on ${branch}, in its own worktree`}>
                      <GitBranch size={11} aria-hidden="true" />
                      <span>{branch.replace(/^agent-forge\/session\//, "")}</span>
                    </span>
                  ) : null}
                </button>
                {onCompare && !active ? (
                  <button
                    type="button"
                    className="btn-ghost session-icon-btn session-rename-btn"
                    aria-label={`Compare ${title} with the open session`}
                    title="Compare with the open session"
                    onClick={() => onCompare(info.sessionId)}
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
                    onClick={() => startRename(info)}
                  >
                    <Pencil size={12} aria-hidden="true" />
                  </button>
                ) : null}
              </li>
            );
          })}
        </ul>
      )}
    </aside>
  );
}
