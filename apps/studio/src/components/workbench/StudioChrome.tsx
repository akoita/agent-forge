import { useCallback } from "react";
import { useStudio } from "../../state/StudioContext";
import { AboutDialog } from "../AboutDialog";
import { ApiKeysDialog } from "../ApiKeysDialog";
import { CommandPalette, ShortcutsView } from "../CommandPalette";
import { DiagnosticsBar } from "../DiagnosticsBar";
import { ProcessesTray } from "../ProcessesTray";
import { QuickOpenModal } from "../QuickOpenModal";
import { VerificationPanel } from "../VerificationPanel";
import { WorkspacePicker } from "../WorkspacePicker";
import type { HistoryItem } from "../../utils/actions";

/** Trays above the status bar, and the status bar itself. */
export function StudioFooter() {
  const { store } = useStudio();
  const { views, viewDispatch, agent, editor, sandbox, client } = store;
  const activeTab = editor.activeTab;
  const sessionId = agent.activeSessionId;

  return (
    <>
      {views.verification ? (
        <VerificationPanel
          run={store.verificationRun}
          onClose={() => viewDispatch({ type: "set", patch: { verification: false } })}
          onOpenLocation={store.openAgentLocation}
          onRerun={client.rerunCommand && sessionId ? (command) => client.rerunCommand!(sessionId, command) : undefined}
          onAskFix={(prompt) => {
            viewDispatch({ type: "set", patch: { verification: false } });
            store.setDraft(prompt);
          }}
        />
      ) : null}

      {views.processes ? (
        <ProcessesTray
          ports={sandbox.ports}
          processes={sandbox.processes}
          onClose={() => viewDispatch({ type: "set", patch: { processes: false } })}
          onPreview={(p) => {
            viewDispatch({ type: "set", patch: { processes: false } });
            void sandbox.openPreview(p);
          }}
          onStopPort={sandbox.stopPort}
          onStopProcess={sandbox.stopProcess}
          loadLog={sandbox.loadLog}
          onAsk={(prompt) => {
            viewDispatch({ type: "set", patch: { processes: false } });
            store.setDraft(prompt);
          }}
        />
      ) : null}

      <DiagnosticsBar
        activePath={activeTab?.path ?? null}
        language={activeTab?.language ?? "plaintext"}
        dirty={activeTab?.dirty ?? false}
        diagnostics={store.diagnostics}
        statusMessage={store.notices.statusMessage}
        previewPorts={sandbox.ports}
        onOpenPreview={client.forwardPreviewPort ? (p) => void sandbox.openPreview(p) : undefined}
        runningProcesses={sandbox.runningCount}
        processesOpen={views.processes}
        onToggleProcesses={
          client.listSandboxActivity && (sandbox.processes.length > 0 || sandbox.ports.length > 0 || views.processes)
            ? () => viewDispatch({ type: "toggleTray", tray: "processes" })
            : undefined
        }
        onSelectDiagnostic={(diag) => store.showFile(diag.path, diag.line)}
      />
    </>
  );
}

/** Dialogs and pickers drawn over the workbench. */
export function StudioDialogs({ history, onPickHistory }: { history: HistoryItem[]; onPickHistory: (item: HistoryItem) => void }) {
  const { store, actions } = useStudio();
  const { views, viewDispatch, agent, conn, keys, tree, client } = store;
  const close = useCallback(
    (view: "palette" | "shortcuts" | "about" | "quickOpen") =>
      viewDispatch({ type: "set", patch: { [view]: false } }),
    [viewDispatch],
  );
  const browse = useCallback(
    async (path: string) => {
      if (!client.browseFolders) throw new Error("This bridge cannot browse folders.");
      return client.browseFolders(path);
    },
    [client],
  );

  return (
    <>
      <WorkspacePicker
        open={conn.connected && views.folderPicker}
        // "" lets the bridge choose: a scratch folder is no place to look for projects.
        initialPath={store.scratch ? "" : client.getSuggestedWorkspace?.() || conn.workspaceRoot}
        currentRoot={store.scratch ? "" : conn.workspaceRoot}
        busy={conn.openingWorkspace}
        browse={browse}
        moving={
          views.movingSession
            ? agent.sessions.find((info) => info.sessionId === views.movingSession)?.title || "Untitled session"
            : undefined
        }
        onOpenFolder={views.movingSession ? store.moveSession : store.openWorkspace}
        onStartScratch={views.movingSession ? undefined : store.startScratch}
        onCancel={() => viewDispatch({ type: "set", patch: { folderPicker: false, movingSession: null } })}
      />
      <ApiKeysDialog
        open={conn.connected && views.apiKeys.open}
        providers={keys.providers}
        storePath={keys.storePath}
        focusProvider={views.apiKeys.provider}
        onSave={keys.save}
        onTest={keys.test}
        onRemove={keys.remove}
        onClose={store.closeApiKeys}
      />
      <CommandPalette
        open={views.palette}
        actions={actions}
        history={history}
        onClose={() => close("palette")}
        onPickHistory={onPickHistory}
      />
      <ShortcutsView open={views.shortcuts} actions={actions} onClose={() => close("shortcuts")} />
      {views.about ? <AboutDialog onClose={() => close("about")} /> : null}
      <QuickOpenModal
        open={views.quickOpen}
        entries={tree.entries}
        onClose={() => close("quickOpen")}
        onSelectFile={(path) => void store.editor.openFile(path)}
      />
    </>
  );
}
