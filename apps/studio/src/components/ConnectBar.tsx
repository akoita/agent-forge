import { useState, type FormEvent } from "react";
import { Loader2 } from "lucide-react";
import type { ThreadStatus } from "../types/workspace";

interface ConnectBarProps {
  connected: boolean;
  connecting: boolean;
  branch: string;
  /** Absolute path of the open workspace, or "" when none is open. */
  workspaceRoot?: string;
  /** Show the folder picker. Omitted when the bridge cannot switch folders. */
  onOpenFolder?: () => void;
  onConnect: (token: string) => Promise<void>;
  onDisconnect: () => Promise<void>;
  onRefresh: () => Promise<void>;
  onOpenQuickSearch: () => void;
  agentPanelOpen: boolean;
  onToggleAgentPanel: () => void;
  memoryPanelOpen?: boolean;
  onToggleMemoryPanel?: () => void;
  superPanelOpen?: boolean;
  /** Thread counts by status, for the live indicator on the Super-Agent button. */
  superCounts?: Partial<Record<ThreadStatus, number>>;
  onToggleSuperPanel?: () => void;
  terminalOpen?: boolean;
  onToggleTerminal?: () => void;
  /** Open the API keys dialog. Omitted when the bridge cannot manage keys. */
  onOpenApiKeys?: () => void;
}

export function ConnectBar({
  connected,
  connecting,
  branch,
  workspaceRoot = "",
  onOpenFolder,
  onConnect,
  onDisconnect,
  onRefresh,
  onOpenQuickSearch,
  agentPanelOpen,
  onToggleAgentPanel,
  memoryPanelOpen = false,
  onToggleMemoryPanel,
  superPanelOpen = false,
  superCounts = {},
  onToggleSuperPanel,
  terminalOpen = false,
  onToggleTerminal,
  onOpenApiKeys,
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
        <span className="studio-brand-title">Agent Forge Studio</span>
        {folderName ? (
          <span className="studio-workspace-name" title={workspaceRoot}>
            {folderName}
          </span>
        ) : null}
        {branch ? <span className="studio-branch-pill">{branch}</span> : null}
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
              <button type="button" className="btn-secondary" onClick={onOpenFolder}>
                Open Folder
              </button>
            ) : null}
            <button type="button" className="btn-secondary" onClick={onOpenQuickSearch}>
              Quick Open (Ctrl+P)
            </button>
            <button type="button" className="btn-secondary" onClick={() => void onRefresh()}>
              Refresh
            </button>
            <button type="button" className="btn-secondary" onClick={onToggleAgentPanel}>
              {agentPanelOpen ? "Hide Agent" : "Show Agent"}
            </button>
            {onToggleMemoryPanel ? (
              <button type="button" className="btn-secondary" onClick={onToggleMemoryPanel}>
                {memoryPanelOpen ? "Hide Memory" : "Memory"}
              </button>
            ) : null}
            {onToggleSuperPanel ? (
              <button
                type="button"
                className={`btn-secondary super-toggle${superPanelOpen ? " is-active" : ""}`}
                aria-pressed={superPanelOpen}
                onClick={onToggleSuperPanel}
              >
                Super-Agent
                <SuperIndicator counts={superCounts} />
              </button>
            ) : null}
            {onToggleTerminal ? (
              <button type="button" className="btn-secondary" onClick={onToggleTerminal}>
                {terminalOpen ? "Hide Terminal" : "Terminal"}
              </button>
            ) : null}
            {onOpenApiKeys ? (
              <button type="button" className="btn-secondary" onClick={onOpenApiKeys}>
                API Keys
              </button>
            ) : null}
            <button type="button" className="btn-danger" onClick={() => void onDisconnect()}>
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

/** Live thread indicator: how many work now, and how many wait for the user. */
function SuperIndicator({ counts }: { counts: Partial<Record<ThreadStatus, number>> }) {
  const working = (counts.running ?? 0) + (counts.checking ?? 0) + (counts.queued ?? 0);
  const waiting = (counts.needs_you ?? 0) + (counts.ready ?? 0) + (counts.conflict ?? 0);
  if (working === 0 && waiting === 0) return null;
  return (
    <span className="super-indicator" aria-hidden="true">
      {working > 0 ? (
        <span className="super-indicator-working" title={`${working} working`}>
          <Loader2 size={12} className="super-spin" />
          {working}
        </span>
      ) : null}
      {waiting > 0 ? (
        <span className="super-indicator-waiting" title={`${waiting} waiting for you`}>
          {waiting}
        </span>
      ) : null}
    </span>
  );
}
