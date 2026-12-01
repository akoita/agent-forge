import { useMemo } from "react";
import { ConnectBar } from "./components/ConnectBar";
import { StudioDialogs, StudioFooter } from "./components/workbench/StudioChrome";
import { Workbench } from "./components/workbench/Workbench";
import type { EditorRenderer } from "./components/CodeEditorPane";
import type { DiffRenderer } from "./components/DiffReviewPane";
import { WebSocketACPClient, type WebSocketConstructor } from "./services/acpClient";
import { HttpWorkspaceClient } from "./services/workspaceClient";
import { useUiUpdateCheck } from "./hooks/useUiUpdateCheck";
import { StudioProvider } from "./state/StudioContext";
import { useStudioCommands } from "./state/useStudioCommands";
import { useStudioStore } from "./state/useStudioStore";
import type { ACPTransport } from "./types/acp";
import type { EditorDiagnostic, WorkspaceTransport } from "./types/workspace";

export interface StudioAppProps {
  transport?: WorkspaceTransport;
  acpTransport?: ACPTransport;
  /** Connection for the Super-Agent chat. Defaults to its own WebSocket client. */
  superAcpTransport?: ACPTransport;
  initialDiagnostics?: EditorDiagnostic[];
  editorRenderer?: EditorRenderer;
  diffRenderer?: DiffRenderer;
  terminalWsFactory?: WebSocketConstructor;
}

const NO_DIAGNOSTICS: EditorDiagnostic[] = [];

/**
 * Studio's shell. State lives in per-domain hooks under `state/`, wired by
 * `useStudioStore`; components read it through `useStudio()`.
 */
export function StudioApp({
  transport,
  acpTransport,
  superAcpTransport,
  initialDiagnostics = NO_DIAGNOSTICS,
  editorRenderer,
  diffRenderer,
  terminalWsFactory,
}: StudioAppProps) {
  const client = useMemo(() => transport ?? new HttpWorkspaceClient(), [transport]);
  const acpClient = useMemo(() => acpTransport ?? new WebSocketACPClient(), [acpTransport]);
  // The Super-Agent chat has its own connection, so its turns never block the Agent's.
  const superAcpClient = useMemo(
    () => superAcpTransport ?? acpTransport ?? new WebSocketACPClient(),
    [superAcpTransport, acpTransport],
  );
  const store = useStudioStore({ client, acpClient, superAcpClient, diagnostics: initialDiagnostics });
  const { actions, history, pickHistory } = useStudioCommands(store);
  const renderers = useMemo(
    () => ({ editorRenderer, diffRenderer, terminalWsFactory }),
    [diffRenderer, editorRenderer, terminalWsFactory],
  );
  const { conn, notices, tree, viewDispatch } = store;
  const uiUpdated = useUiUpdateCheck();

  return (
    <StudioProvider value={{ store, actions, renderers }}>
      <div className="studio-shell">
        <ConnectBar
          connected={conn.connected}
          connecting={conn.connecting}
          git={tree.git}
          onOpenFile={(path) => void store.editor.openFile(path)}
          onRefreshGit={() => void tree.refreshGit().catch(() => undefined)}
          workspaceRoot={conn.workspaceRoot}
          onOpenFolder={
            conn.canOpenFolder ? () => viewDispatch({ type: "set", patch: { folderPicker: true } }) : undefined
          }
          onConnect={store.connectWithToken}
          onDisconnect={store.disconnect}
        />

        {uiUpdated ? (
          <div className="update-banner" role="status">
            <span>Studio was updated while this tab was open. Reload to use the new version.</span>
            <button type="button" className="btn-primary" onClick={() => window.location.reload()}>
              Reload
            </button>
          </div>
        ) : null}

        {notices.errorBanner ? (
          <div className="error-banner" role="alert">
            <span>{notices.errorBanner}</span>
            <button type="button" className="btn-secondary" onClick={notices.clearError}>
              Dismiss
            </button>
          </div>
        ) : null}

        <Workbench />
        <StudioFooter />
        <StudioDialogs history={history} onPickHistory={pickHistory} />
      </div>
    </StudioProvider>
  );
}

export default StudioApp;
