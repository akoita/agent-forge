import { Bell, BellOff, ChevronRight, GitBranchPlus, Plus, Search, X } from "lucide-react";
import { useMemo, useRef, useState } from "react";
import type { SessionInfo } from "../types/acp";
import { DeleteQuestion, SessionRow, sessionStatus } from "./SessionRow";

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
  /** Put a session away, or bring it back. */
  onArchive?: (sessionId: string, archived: boolean) => void;
  /** Delete a session for good; asked for confirmation first. */
  onDelete?: (sessionId: string) => void;
  /** Move a conversation into a project; only for those without one. */
  onMove?: (sessionId: string) => void;
  /** Conversations without a project: each has a folder that goes with it. */
  ownFolders?: boolean;
  notifications?: SessionNotifications;
  onClose: () => void;
}

/**
 * The folder's sessions, newest first: title, status and last activity, with
 * search, rename, archive and delete. Forks show the session they came from.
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
  onArchive,
  onDelete,
  onMove,
  ownFolders = false,
  notifications,
  onClose,
}: SessionSidebarProps) {
  const [query, setQuery] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [archivedOpen, setArchivedOpen] = useState(false);
  /** The session asked to be deleted, until the user confirms. */
  const [deleting, setDeleting] = useState<string | null>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const titles = useMemo(
    () => new Map(sessions.map((s) => [s.sessionId, s.title || "Untitled session"])),
    [sessions],
  );
  const needle = query.trim().toLowerCase();
  const shown = needle
    ? sessions.filter((s) => (s.title || "Untitled session").toLowerCase().includes(needle))
    : sessions;
  const current = shown.filter((s) => !s._meta?.archived);
  const archived = shown.filter((s) => s._meta?.archived);
  // A search looks everywhere, and the open session is never hidden.
  const archivedShown = archivedOpen || Boolean(needle) || archived.some((s) => s.sessionId === activeSessionId);
  const noun = ownFolders ? "conversation" : "session";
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

  const row = (info: SessionInfo) => {
    const id = info.sessionId;
    const title = titles.get(id) ?? "Untitled session";
    if (editing === id) {
      return (
        <li key={id} className="session-row is-editing">
          <input
            className="token-input session-rename-input"
            aria-label={`Rename ${title}`}
            value={draft}
            maxLength={120}
            autoFocus
            onChange={(ev) => setDraft(ev.target.value)}
            onBlur={() => void finishRename(id, true)}
            onKeyDown={(ev) => {
              if (ev.key === "Enter") {
                ev.preventDefault();
                void finishRename(id, true);
              } else if (ev.key === "Escape") {
                ev.preventDefault();
                void finishRename(id, false);
              }
            }}
          />
        </li>
      );
    }
    if (deleting === id) {
      return (
        <DeleteQuestion
          key={id}
          title={title}
          ownFolder={ownFolders}
          onCancel={() => setDeleting(null)}
          onConfirm={() => {
            setDeleting(null);
            onDelete?.(id);
          }}
        />
      );
    }
    const active = id === activeSessionId;
    const parent = info._meta?.forkedFrom;
    return (
      <SessionRow
        key={id}
        info={info}
        title={title}
        status={sessionStatus(info, working.has(id), waiting.has(id))}
        active={active}
        locked={switchDisabled && !active}
        busy={working.has(id) || waiting.has(id)}
        forkedFrom={parent ? (titles.get(parent) ?? "another session") : undefined}
        ownFolder={ownFolders}
        onSelect={() => onSelect(id)}
        onCompare={onCompare && !active ? () => onCompare(id) : undefined}
        onRename={onRename ? () => startRename(info) : undefined}
        onArchive={onArchive ? (put) => onArchive(id, put) : undefined}
        onDelete={onDelete ? () => setDeleting(id) : undefined}
        onMove={onMove ? () => onMove(id) : undefined}
      />
    );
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
          <p>{ownFolders ? "No conversations yet." : "No sessions in this folder yet."}</p>
          <button type="button" className="btn-secondary" onClick={onNew} disabled={switchDisabled}>
            Start a {noun}
          </button>
        </div>
      ) : shown.length === 0 ? (
        <div className="empty-hint">No session matches “{query.trim()}”.</div>
      ) : (
        <ul
          className="session-list"
          ref={listRef}
          aria-label={ownFolders ? "Conversations" : "Sessions in this folder"}
          onKeyDown={(ev) => {
            if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
            const items = [...(listRef.current?.querySelectorAll<HTMLButtonElement>(".session-item") ?? [])];
            const at = items.indexOf(document.activeElement as HTMLButtonElement);
            if (at < 0) return;
            ev.preventDefault();
            items[Math.max(0, Math.min(items.length - 1, at + (ev.key === "ArrowDown" ? 1 : -1)))]?.focus();
          }}
        >
          {current.map(row)}
          {current.length === 0 && !needle ? (
            <li className="empty-hint">Every {noun} is archived. Start a new one, or restore one below.</li>
          ) : null}
          {archived.length > 0 ? (
            <li className="session-archived">
              <button
                type="button"
                className="session-archived-toggle"
                aria-expanded={archivedShown}
                onClick={() => setArchivedOpen(!archivedShown)}
              >
                <ChevronRight size={12} aria-hidden="true" className="session-archived-chevron" />
                Archived
                <span className="session-archived-count">{archived.length}</span>
              </button>
              {archivedShown ? (
                <ul className="session-archived-list" aria-label={`Archived ${noun}s`}>
                  {archived.map(row)}
                </ul>
              ) : null}
            </li>
          ) : null}
        </ul>
      )}
    </aside>
  );
}
