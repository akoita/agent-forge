import { useRef } from "react";
import { useStudio } from "../../state/StudioContext";
import { EDITOR_WIDTH_MAX } from "../../state/useStudioCommands";
import { DEFAULT_LAYOUT } from "../../types/workspace";
import { ActivityBar } from "../ActivityBar";
import { AgentPanel } from "../AgentPanel";
import { FileExplorer } from "../FileExplorer";
import { MemoryPanel } from "../MemoryPanel";
import { ResizeHandle } from "../ResizeHandle";
import { SuperAgentPanel } from "../SuperAgentPanel";
import { EditorColumn } from "./EditorColumn";

const EDITOR_WIDTH_MIN = 20;
const EXPLORER_WIDTH_MIN = 160;
const EXPLORER_WIDTH_MAX = 480;

/** The activity bar and the main row: files, agent, editor column and side panels. */
export function Workbench() {
  const { store, actions } = useStudio();
  const { views, viewDispatch, layout, updateLayout, agent, conn, editor, tree, memory, superAgent, sandbox, client } =
    store;
  const mainRowRef = useRef<HTMLDivElement>(null);

  // With the agent open, the file pane shows only when it has something in it.
  // Editor focus keeps the file pane open, with the welcome screen when it is empty.
  const editorVisible =
    !views.agent ||
    layout.focus === "editor" ||
    editor.tabs.length > 0 ||
    views.reviewingDiff ||
    views.previewOpen ||
    views.terminal;

  return (
    <div className="studio-body">
      <ActivityBar
        actions={actions}
        pressed={{
          "view.explorer": !layout.explorerCollapsed,
          "view.agent": views.agent,
          "view.terminal": views.terminal,
          "agent.verify": views.verification,
          "view.processes": views.processes,
          "view.memory": views.memory,
          "view.superAgent": views.superAgent,
          "view.focus": layout.focus === "editor",
          "agent.reviewDiffs": views.reviewingDiff,
        }}
        badges={{
          "agent.reviewDiffs": store.allDiffs.filter((d) => !d.applied).length,
          "view.superAgent": superAgent.state?.summary.unresolved_inbox ?? 0,
          "view.processes": sandbox.runningCount,
        }}
      />
      <div className="studio-main" ref={mainRowRef}>
        {layout.explorerCollapsed ? null : (
          <>
            <FileExplorer
              width={layout.explorerWidth}
              entries={tree.entries}
              activePath={editor.activePath}
              dirtyPaths={editor.dirtyPaths}
              gitStatusMap={tree.gitStatusMap}
              onSelectFile={(path) => store.showFile(path)}
            />
            <ResizeHandle
              label="Resize file explorer"
              pane="before"
              unit="px"
              value={layout.explorerWidth}
              min={EXPLORER_WIDTH_MIN}
              max={EXPLORER_WIDTH_MAX}
              defaultValue={DEFAULT_LAYOUT.explorerWidth}
              containerRef={mainRowRef}
              onChange={(value) => updateLayout({ explorerWidth: Math.round(value) })}
            />
          </>
        )}

        {views.agent ? (
          <AgentPanel
            connected={conn.connected}
            connectionState={agent.connectionState}
            sessions={agent.sessions}
            activeSessionId={agent.activeSessionId}
            configOptions={agent.configOptions}
            availableCommands={agent.availableCommands}
            planEntries={agent.planEntries}
            timeline={agent.timeline}
            pendingPermission={agent.pendingPermission}
            pendingPermissionCount={agent.pendingPermissionCount}
            usage={agent.usage}
            promptRunning={agent.promptRunning}
            agentError={agent.agentError}
            onDismissError={() => agent.setAgentError("")}
            onSelectSession={(sessionId) => void agent.selectSession(sessionId)}
            onNewSession={() => void agent.createNewSession()}
            onChangeConfig={(configId, value) => void agent.changeConfigOption(configId, value)}
            imageInputSupported={agent.imageInputSupported}
            onSendPrompt={(text, images) => void agent.submitPrompt(text, images)}
            modelHealth={agent.modelHealth}
            onRecheckModel={agent.recheckModel}
            onDryRun={agent.promptRunning ? undefined : store.runDryRun}
            onCancelTurn={agent.cancelTurn}
            onRespondPermission={agent.respondPermission}
            onOpenLocation={store.openAgentLocation}
            onReviewDiff={store.openAgentDiff}
            files={tree.entries}
            draftStore={store.draftStore}
            composerRef={store.composerRef}
            missingKey={store.missingKey}
            onAddKey={store.openApiKeys}
            onRewindTurn={agent.canRewind ? (turn, scope) => void store.rewindTurn(turn, scope) : undefined}
          />
        ) : null}

        {views.agent && editorVisible ? (
          <ResizeHandle
            label="Resize file pane"
            value={layout.editorWidth}
            min={EDITOR_WIDTH_MIN}
            max={EDITOR_WIDTH_MAX}
            defaultValue={layout.focus === "editor" ? EDITOR_WIDTH_MAX : DEFAULT_LAYOUT.editorWidth}
            containerRef={mainRowRef}
            onChange={(value) => updateLayout({ editorWidth: Math.round(value) })}
          />
        ) : null}

        <EditorColumn visible={editorVisible} />

        <MemoryPanel
          open={views.memory}
          connected={conn.connected}
          memoryPath={memory.path}
          entries={memory.entries}
          loading={memory.loading}
          onAdd={memory.add}
          onRemove={memory.remove}
          onClear={memory.clear}
          onRefresh={memory.load}
          onOpenRawFile={(path) => store.showFile(path)}
          onClose={() => viewDispatch({ type: "set", patch: { memory: false } })}
        />

        <SuperAgentPanel
          open={views.superAgent}
          connected={conn.connected}
          state={superAgent.state}
          loading={superAgent.loading}
          onRefresh={superAgent.load}
          workerModelLabel={[store.workerProvider, store.workerModel].filter(Boolean).join(" / ")}
          onRouteInput={superAgent.routeInput}
          onDispatch={client.dispatchSuperTickets ? superAgent.dispatch : undefined}
          onCancelTicket={client.cancelSuperTicket ? superAgent.cancelTicket : undefined}
          onAskAgent={(text) => {
            viewDispatch({ type: "set", patch: { agent: true } });
            void agent.submitPrompt(text);
          }}
          onResolveInbox={superAgent.resolveInbox}
          onIntegrateReady={superAgent.integrateReady}
          onReviewTicketDiff={superAgent.reviewTicketDiff}
          onClose={() => viewDispatch({ type: "set", patch: { superAgent: false } })}
        />
      </div>
    </div>
  );
}
