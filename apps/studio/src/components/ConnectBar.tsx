import { FolderOpen, LogOut, SquareTerminal } from "lucide-react";
import { formatChord } from "../utils/actions";
import { useState, type FormEvent } from "react";
import type { GitStatusResponse } from "../types/workspace";
import { GitRepoChip } from "./GitRepoChip";
import { ProjectTabs } from "./ProjectTabs";
import type { ProjectHost } from "../state/projects";

interface ConnectBarProps {
  connected: boolean;
  connecting: boolean;
  /** The open folder's git status, or null before it loads. */
  git: GitStatusResponse | null;
  onOpenFile?: (path: string) => void;
  onRefreshGit?: () => void;
  /** Absolute path of the open workspace, or "" when none is open. */
  workspaceRoot?: string;
  /** Show the folder picker. Omitted when the bridge cannot switch folders. */
  onOpenFolder?: () => void;
  onConnect: (token: string) => Promise<void>;
  onDisconnect: () => Promise<void>;
  /** Open projects, shown as tabs instead of the folder name. */
  host?: ProjectHost;
}

export function ConnectBar({
  connected,
  connecting,
  git,
  onOpenFile,
  onRefreshGit,
  workspaceRoot = "",
  onOpenFolder,
  onConnect,
  onDisconnect,
  host,
}: ConnectBarProps) {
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
        <span className="studio-brand-mark">
          <SquareTerminal className="studio-brand-icon" size={18} aria-hidden="true" />
          <span className="studio-brand-title">Agent Forge Studio</span>
        </span>
        {host && connected ? (
          <>
            <span className="studio-brand-sep" aria-hidden="true">
              /
            </span>
            <ProjectTabs host={host} onOpenFolder={onOpenFolder} />
          </>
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
          <GitRepoChip status={git} onOpenFile={onOpenFile} onRefresh={onRefreshGit} />
        ) : null}
      </div>

      <div className="studio-topbar-actions">
        {waitingForFolder ? (
          <>
            <button type="button" className="btn-primary" onClick={onOpenFolder}>
              Open Folder
            </button>
            <button type="button" className="btn-danger" onClick={() => void onDisconnect()}>
              Disconnect
            </button>
          </>
        ) : connected ? (
          <>
            {onOpenFolder ? (
              <button type="button" className="btn-secondary btn-icon-text" onClick={onOpenFolder}>
                <FolderOpen size={16} aria-hidden="true" />
                Open Folder
              </button>
            ) : null}
            <span className="studio-topbar-hint">
              <kbd>{formatChord({ mod: true, shift: true, key: "p" })}</kbd> all actions
            </span>
            <button
              type="button"
              className="btn-quiet is-danger btn-icon-text"
              onClick={() => void onDisconnect()}
              title="Disconnect from the bridge"
            >
              <LogOut size={16} aria-hidden="true" />
              Disconnect
            </button>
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
