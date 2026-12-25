import { Columns2, FolderOpen, GitCompare, PanelLeft, Search, SquareTerminal, type LucideIcon } from "lucide-react";
import { formatChord, type StudioAction } from "../utils/actions";
import { useState, type FormEvent } from "react";
import type { GitStatusResponse, FactoryReportResponse, MergedChangesResponse, VerificationSummary } from "../types/workspace";
import { GitRepoChip } from "./GitRepoChip";
import { ProjectTabs } from "./ProjectTabs";
import { UpdateButton } from "./UpdateButton";
import type { ProjectHost } from "../state/projects";

interface ConnectBarProps {
  connected: boolean;
  connecting: boolean;
  /** The open folder's git status, or null before it loads. */
  git: GitStatusResponse | null;
  onOpenFile?: (path: string) => void;
  /** Ask the remote for newer commits; resolves to why it could not be asked, or "". */
  onCheckRemote?: () => Promise<string>;
  /** Fast-forward the branch from its remote. */
  onUpdateBranch?: () => void;
  /** Count the changes made here that are on the main branch. */
  loadMerged?: () => Promise<MergedChangesResponse>;
  loadFactory?: () => Promise<FactoryReportResponse>;
  /** Absolute path of the open workspace, or "" when none is open. */
  workspaceRoot?: string;
  /** Show the folder picker. Omitted when the bridge cannot switch folders. */
  onOpenFolder?: () => void;
  onConnect: (token: string) => Promise<void>;
  /** Open projects, shown as tabs instead of the folder name. */
  host?: ProjectHost;
  /** The action registry, for the search button and the layout toggles. */
  actions?: StudioAction[];
  /** Views that are open, by action id. */
  pressed?: Record<string, boolean>;
  /** Hunks or diffs waiting for review. */
  changeCount?: number;
  /** Whether the open chat is working, then how its latest turn was checked; opens the verification log. */
  verification?: VerificationSummary;
  verificationOpen?: boolean;
  onOpenVerification?: () => void;
  /** The side bar is hidden: its button then carries what needs you. */
  sideBarHidden?: boolean;
  waitingCount?: number;
  /** Receives the element the open chat puts its header in. */
  headerSlotRef?: (element: HTMLElement | null) => void;
}

/** What opens in the right column, toggled above it. */
const TOGGLES: { id: string; icon: LucideIcon; label: string; iconOnly?: boolean }[] = [
  { id: "agent.reviewDiffs", icon: GitCompare, label: "Changes" },
  { id: "view.terminal", icon: SquareTerminal, label: "Terminal" },
  { id: "view.focus", icon: Columns2, label: "Focus", iconOnly: true },
];

export function ConnectBar({
  connected,
  connecting,
  git,
  onOpenFile,
  onCheckRemote,
  loadMerged,
  loadFactory,
  onUpdateBranch,
  workspaceRoot = "",
  onOpenFolder,
  onConnect,
  host,
  actions = [],
  pressed = {},
  changeCount = 0,
  verification,
  verificationOpen = false,
  onOpenVerification,
  sideBarHidden = false,
  waitingCount = 0,
  headerSlotRef,
}: ConnectBarProps) {
  const byId = new Map(actions.map((action) => [action.id, action]));
  const palette = byId.get("palette.open");
  const sideBar = byId.get("view.activityBar");
  const [tokenInput, setTokenInput] = useState("");
  const folderName = workspaceRoot.split(/[\\/]/).filter(Boolean).pop() ?? "";
  const waitingForFolder = connected && Boolean(onOpenFolder) && !workspaceRoot;

  async function handleSubmit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    const submitted = tokenInput;
    setTokenInput("");
    await onConnect(submitted);
  }

  return (
    <header className="studio-topbar">
      <div className="studio-brand">
        <span className="studio-brand-mark" title={connected ? undefined : "Agent Forge Studio"}>
          {connected && sideBar ? (
            <button
              type="button"
              className="topbar-toggle"
              aria-label="Side bar"
              aria-pressed={!sideBarHidden}
              title={`${sideBar.title}${sideBar.keys ? ` (${formatChord(sideBar.keys)})` : ""}${
                sideBarHidden && waitingCount > 0 ? ` · ${waitingCount} need you` : ""
              }`}
              onClick={sideBar.run}
            >
              <PanelLeft size={18} strokeWidth={1.75} aria-hidden="true" />
              {sideBarHidden && waitingCount > 0 ? (
                <span className="topbar-count">{waitingCount > 99 ? "99+" : waitingCount}</span>
              ) : null}
            </button>
          ) : (
            <SquareTerminal className="studio-brand-icon" size={18} aria-hidden="true" />
          )}
          <span className={connected ? "sr-only" : "studio-brand-title"}>Agent Forge Studio</span>
        </span>
        {host && connected ? (
          <ProjectTabs host={host} onOpenFolder={onOpenFolder} />
        ) : folderName ? (
          <>
            <span className="studio-brand-sep" aria-hidden="true">
              /
            </span>
            <span className="studio-workspace-name" title={workspaceRoot}>
              {folderName}
            </span>
          </>
        ) : null}
        {git && git.is_repo !== false && (git.branch || git.detached) ? (
          <GitRepoChip status={git} onOpenFile={onOpenFile} onCheck={onCheckRemote} onUpdate={onUpdateBranch} loadMerged={loadMerged} loadFactory={loadFactory} />
        ) : null}
      </div>

      {connected ? <div className="topbar-chat" ref={headerSlotRef} /> : null}

      <div className="studio-topbar-actions">
        <UpdateButton />
        {waitingForFolder ? (
          <button type="button" className="btn-primary" onClick={onOpenFolder}>
            Open Folder
          </button>
        ) : connected ? (
          <>
            {onOpenFolder && !host ? (
              <button type="button" className="btn-quiet btn-icon-text" onClick={onOpenFolder}>
                <FolderOpen size={16} aria-hidden="true" />
                Open Folder
              </button>
            ) : null}
            {palette ? (
              <button type="button" className="studio-topbar-hint" title={`Search every action${palette.keys ? ` (${formatChord(palette.keys)})` : ""}`} aria-label="Actions" onClick={palette.run}>
                <Search size={14} aria-hidden="true" />
                <span className="topbar-label">Actions</span>
              </button>
            ) : null}
            {/* One status for the open chat: running, then how the turn was checked. */}
            {verification && onOpenVerification && (verification.status !== "idle" || verificationOpen) ? (
              <button
                type="button"
                className={`verification-pill verification-${verification.status}`}
                aria-label={verification.status === "running" ? "Agent: running" : `Verify: ${verification.status}`}
                title={`${verification.detail}. Open the verification log`}
                aria-expanded={verificationOpen}
                onClick={onOpenVerification}
              >
                {verification.status}
              </button>
            ) : null}
            <div className="topbar-toggles" role="group" aria-label="Right column">
              {TOGGLES.map(({ id, icon: Icon, label, iconOnly }) => {
                const action = byId.get(id);
                if (!action) return null;
                const count = id === "agent.reviewDiffs" ? changeCount : 0;
                const keys = action.keys ? ` (${formatChord(action.keys)})` : "";
                return (
                  <button
                    key={id}
                    type="button"
                    className={`topbar-toggle${pressed[id] ? " is-active" : ""}`}
                    aria-label={label}
                    aria-pressed={Boolean(pressed[id])}
                    title={`${action.title}${keys}`}
                    disabled={!action.enabled}
                    onClick={action.run}
                  >
                    <Icon size={16} strokeWidth={1.75} aria-hidden="true" />
                    {iconOnly ? null : <span className="topbar-label">{label}</span>}
                    {count > 0 ? <span className="topbar-count">{count > 99 ? "99+" : count}</span> : null}
                  </button>
                );
              })}
            </div>
          </>
        ) : (
          <form className="studio-connect-form" onSubmit={(ev) => void handleSubmit(ev)}>
            <label htmlFor="bridge-token-input" className="sr-only">
              ACP Bridge Token
            </label>
            <input
              id="bridge-token-input"
              type="password"
              value={tokenInput}
              onChange={(ev) => setTokenInput(ev.target.value)}
              placeholder="AGENT_FORGE_ACP_TOKEN"
              autoComplete="off"
              className="token-input"
            />
            <button type="submit" className="btn-primary" disabled={connecting}>
              {connecting ? "Connecting..." : "Connect"}
            </button>
          </form>
        )}
      </div>
    </header>
  );
}
