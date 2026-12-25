import { useEffect, useMemo, useState } from "react";
import { ConnectBar } from "./components/ConnectBar";
import { InstallingUpdate } from "./components/InstallingUpdate";
import { StudioDialogs, StudioFooter } from "./components/workbench/StudioChrome";
import { Workbench } from "./components/workbench/Workbench";
import type { EditorRenderer } from "./components/CodeEditorPane";
import type { DiffRenderer } from "./components/DiffReviewPane";
import { WebSocketACPClient, type WebSocketConstructor } from "./services/acpClient";
import { HttpWorkspaceClient } from "./services/workspaceClient";
import { useUiUpdateCheck } from "./hooks/useUiUpdateCheck";
import { StudioProvider } from "./state/StudioContext";
import { useDesktopUpdate } from "./state/desktopUpdates";
import { HeaderSlotContext } from "./state/headerSlot";
import { useStudioCommands } from "./state/useStudioCommands";
import { useStudioStore } from "./state/useStudioStore";
import { useProjectShell, type ProjectHost } from "./state/projects";
import type { ACPTransport } from "./types/acp";
import type { EditorDiagnostic, WorkspaceTransport } from "./types/workspace";

export interface StudioAppProps {
  transport?: WorkspaceTransport;
  acpTransport?: ACPTransport;
  initialDiagnostics?: EditorDiagnostic[];
  editorRenderer?: EditorRenderer;
  diffRenderer?: DiffRenderer;
  terminalWsFactory?: WebSocketConstructor;
  /** The multi-project shell; set by `StudioRoot`. */
  host?: ProjectHost;
  /** False while this project is open in the background. */
  active?: boolean;
}

const NO_DIAGNOSTICS: EditorDiagnostic[] = [];

/**
 * Studio's shell. State lives in per-domain hooks under `state/`, wired by
 * `useStudioStore`; components read it through `useStudio()`.
 */
export function StudioApp({
  transport,
  acpTransport,
  initialDiagnostics = NO_DIAGNOSTICS,
  editorRenderer,
  diffRenderer,
  terminalWsFactory,
  host,
  active = true,
}: StudioAppProps) {
  const client = useMemo(() => transport ?? new HttpWorkspaceClient(), [transport]);
  const acpClient = useMemo(() => acpTransport ?? new WebSocketACPClient(), [acpTransport]);
  // A closed project's view unmounts: drop the connections it opened itself.
  useEffect(
    () => () => {
      if (!acpTransport) acpClient.disconnect();
    },
    [acpClient, acpTransport],
  );
  const store = useStudioStore({ client, acpClient, diagnostics: initialDiagnostics, host, active });
  const { actions, history, pickHistory } = useStudioCommands(store);
  const renderers = useMemo(
    () => ({ editorRenderer, diffRenderer, terminalWsFactory }),
    [diffRenderer, editorRenderer, terminalWsFactory],
  );
  const { conn, layout, notices, tree, views, viewDispatch } = store;
  const uiUpdated = useUiUpdateCheck();
  const [headerSlot, setHeaderSlot] = useState<HTMLElement | null>(null);

  return (
    <StudioProvider value={{ store, actions, renderers }}>
      <div className="studio-shell">
        <ConnectBar
          connected={conn.connected}
          connecting={conn.connecting}
          git={tree.git}
          onOpenFile={(path) => void store.editor.openFile(path)}
          onCheckRemote={tree.checkRemote}
          loadMerged={tree.loadMerged}
          loadFactory={tree.loadFactory}
          onUpdateBranch={() => void store.superAgent.pull()}
          workspaceRoot={conn.workspaceRoot}
          host={store.project ? host : undefined}
          onOpenFolder={
            conn.canOpenFolder ? () => viewDispatch({ type: "set", patch: { folderPicker: true } }) : undefined
          }
          onConnect={store.connectWithToken}
          verification={store.agent.verification}
          verificationOpen={views.verification}
          onOpenVerification={() => viewDispatch({ type: "toggleTray", tray: "verification" })}
          sideBarHidden={layout.activityHidden ?? false}
          waitingCount={store.superAgent.waitingCount + store.agent.waitingSessionIds.length}
          headerSlotRef={setHeaderSlot}
          actions={actions}
          pressed={{
            "agent.reviewDiffs": views.reviewingDiff || views.changes,
            "view.terminal": views.terminal,
            "view.focus": layout.focus === "editor",
          }}
          changeCount={store.changes.enabled ? store.changes.hunkCount : store.allDiffs.filter((d) => !d.applied).length}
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

        <HeaderSlotContext.Provider value={headerSlot}>
          <Workbench />
        </HeaderSlotContext.Provider>
        <StudioFooter />
        <StudioDialogs history={history} onPickHistory={pickHistory} />
      </div>
    </StudioProvider>
  );
}

/**
 * Studio with several projects open at once. Each open project keeps its own
 * view, mounted while another one is on screen, so its sessions and running
 * agents carry on. A bridge that cannot scope requests gets one plain view.
 */
export function StudioRoot(props: StudioAppProps) {
  const update = useDesktopUpdate()?.state;
  const installing = update?.phase === "installing";
  const [dismissed, setDismissed] = useState(false);
  useEffect(() => {
    if (!installing) setDismissed(false);
  }, [installing]);
  const covered = installing && !dismissed;
  return (
    <>
      <div className="studio-projects" inert={covered}>
        <StudioProjects {...props} />
      </div>
      {covered ? <InstallingUpdate update={update} onDismiss={() => setDismissed(true)} /> : null}
    </>
  );
}

function StudioProjects(props: StudioAppProps) {
  const base = useMemo(() => props.transport ?? new HttpWorkspaceClient(), [props.transport]);
  const shell = useProjectShell(base);
  if (!shell) return <StudioApp {...props} transport={base} />;
  const { host, clientFor } = shell;
  if (host.projects.length === 0) {
    // Signs in and asks for the first folder.
    return <StudioApp key="launcher" {...props} transport={base} host={host} />;
  }
  return (
    <>
      {host.projects.map((p) => (
        <div key={p.root} className="studio-project-frame" hidden={p.root !== host.active}>
          <StudioApp {...props} transport={clientFor(p.root)} host={host} active={p.root === host.active} />
        </div>
      ))}
    </>
  );
}

export default StudioRoot;
