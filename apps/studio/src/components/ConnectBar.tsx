import { useState, type FormEvent } from "react";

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
  superInboxCount?: number;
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
  superInboxCount = 0,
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
              <button type="button" className="btn-secondary" onClick={onToggleSuperPanel}>
                {superPanelOpen
                  ? "Hide Super-Agent"
                  : superInboxCount > 0
                    ? `Super-Agent (${superInboxCount})`
                    : "Super-Agent"}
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
