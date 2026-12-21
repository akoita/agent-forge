import { useMemo, useRef } from "react";
import { useStudio } from "../../state/StudioContext";
import { EDITOR_WIDTH_MAX } from "../../state/useStudioCommands";
import { DEFAULT_LAYOUT, type SandboxImageClient } from "../../types/workspace";
import { ActivityBar } from "../ActivityBar";
import { PlanPanel } from "../PlanPanel";
import { AgentPanel } from "../AgentPanel";
import { FileExplorer } from "../FileExplorer";
import { ExtensionsPanel } from "../ExtensionsPanel";
import { MemoryPanel } from "../MemoryPanel";
import { ResizeHandle } from "../ResizeHandle";
import { SessionSidebar } from "../SessionSidebar";
import { SuperAgentPanel } from "../SuperAgentPanel";
import { EditorColumn } from "./EditorColumn";

const EDITOR_WIDTH_MIN = 20;
const EXPLORER_WIDTH_MIN = 160;
const EXPLORER_WIDTH_MAX = 480;

/** The activity bar and the main row: files, agent, editor column and side panels. */
export function Workbench() {
  const { store, actions } = useStudio();
  const { views, viewDispatch, layout, updateLayout, agent, conn, editor, tree, memory, superAgent, client } =
    store;
  const mainRowRef = useRef<HTMLDivElement>(null);
  const sandboxImages = useMemo<SandboxImageClient | undefined>(() => {
    const { getSandboxImage, buildSandboxImage } = client;
    if (!getSandboxImage || !buildSandboxImage) return undefined;
    return {
      getSandboxImage: (image) => getSandboxImage.call(client, image),
      buildSandboxImage: (image) => buildSandboxImage.call(client, image),
    };
  }, [client]);

  // With the agent open, the file pane shows only when it has something in it.
  // Editor focus keeps the file pane open, with the welcome screen when it is empty.
  const chatOpen = views.agent || views.superAgent;
  const superSession = superAgent.session;
  const editorVisible =
    !chatOpen ||
    layout.focus === "editor" ||
    editor.tabs.length > 0 ||
    views.reviewingDiff ||
    views.changes ||
    views.previewOpen ||
    Boolean(views.compareWith) ||
    views.terminal;

  return (
    <div className="studio-body">
      <ActivityBar
        actions={actions}
        pressed={{
          "view.explorer": !layout.explorerCollapsed,
          "view.agent": views.agent,
          "view.sessions": views.sessions && views.agent,
          "view.terminal": views.terminal,
          "view.memory": views.memory,
          "view.extensions": views.extensions,
          "view.superAgent": views.superAgent,
          "view.focus": layout.focus === "editor",
          "agent.reviewDiffs": views.reviewingDiff || views.changes,
        }}
        live={{ "view.superAgent": superAgent.workingCount }}
        expanded={layout.activityExpanded}
        badges={{
          "agent.reviewDiffs": store.changes.enabled
            ? store.changes.hunkCount
            : store.allDiffs.filter((d) => !d.applied).length,
          "view.superAgent": superAgent.waitingCount,
          "view.sessions": agent.waitingSessionIds.length,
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

        {views.superAgent ? (
          <SuperAgentPanel
            threadPaneWidth={layout.threadPaneWidth}
            onThreadPaneWidthChange={(value) => updateLayout({ threadPaneWidth: value })}
            chat={{
              connected: conn.connected,
              connectionState: superSession.connectionState,
              sessions: superSession.sessions,
              activeSessionId: superSession.activeSessionId,
              configOptions: superSession.configOptions,
              availableCommands: [],
              planEntries: superSession.planEntries,
              timeline: superSession.timeline,
              pendingPermission: superSession.pendingPermission,
              pendingPermissionCount: superSession.pendingPermissionCount,
              usage: superSession.usage,
              promptRunning: superSession.promptRunning,
              agentError: superSession.agentError,
              onDismissError: () => superSession.setAgentError(""),
              onSelectSession: (sessionId) => void superSession.selectSession(sessionId),
              onNewSession: () => void superSession.createNewSession(),
              onChangeConfig: (configId, value) => void superSession.changeConfigOption(configId, value),
              imageInputSupported: superSession.imageInputSupported,
              files: tree.entries,
              mentions: store.mentions,
              onSendPrompt: (text, images, context) =>
                void superSession.submitPrompt(text, images, {}, context),
              modelHealth: superSession.modelHealth,
              onRecheckModel: superSession.recheckModel,
              onCancelTurn: superSession.cancelTurn,
              onRespondPermission: superSession.respondPermission,
              onOpenLocation: store.openAgentLocation,
              draftStore: store.draftStore,
              missingKey: store.missingKey,
              onAddKey: store.openApiKeys,
            }}
            threads={superAgent.threads}
            counts={superAgent.counts}
            settings={superAgent.settings}
            selectedThreadId={superAgent.selectedThreadId}
            threadDetail={superAgent.detail}
            busy={superAgent.busy}
            integrations={superAgent.integrations}
            modelLabel={["provider", "model"]
              .map((id) => superSession.configOptions.find((opt) => opt.id === id)?.currentValue)
              .filter(Boolean)
              .join(" / ")}
            onSelectThread={superAgent.selectThread}
            onMessageThread={superAgent.message}
            onApproveThread={client.approveThread ? superAgent.approve : undefined}
            onAnswerHostRequest={client.answerHostRequest ? superAgent.answerHostRequest : undefined}
            inbox={superAgent.inbox}
            onAnswerInbox={client.resolveInboxItem ? (id, decision, done) => void superAgent.resolveInbox(id, decision, done) : undefined}
            onFixInbox={client.fixInboxItem ? (id) => void superAgent.fixInbox(id) : undefined}
            onRetryThread={
              client.retryThread
                ? (id, model, fresh) => {
                    // Keep the chat's model chip, and later runs, on the model picked here.
                    if (model) void superSession.changeConfigOption("model", model);
                    void superAgent.retry(id, model, fresh);
                  }
                : undefined
            }
            onCancelThread={client.cancelThread ? superAgent.cancel : undefined}
            onIntegrateThread={client.integrateThread ? (id) => void superAgent.integrate(id) : undefined}
            onOpenThreadPullRequest={
              client.openThreadPullRequest ? (id) => void superAgent.openPullRequest(id) : undefined
            }
            onApplyThread={client.applyThread ? (id) => void superAgent.apply(id) : undefined}
            onResolveThread={client.resolveThread ? (id) => void superAgent.resolve(id) : undefined}
            onApplyThreadWithMarkers={
              client.applyThread ? (id) => void superAgent.apply(id, undefined, true) : undefined
            }
            onPull={client.pullBranch ? () => void superAgent.pull() : undefined}
            folder={superAgent.folder}
            onMakeGitRepository={
              client.makeGitRepository ? () => void superAgent.makeGitRepository() : undefined
            }
            onReviewThreadDiff={client.getSuperTicketDiff ? (thread) => void superAgent.reviewThreadDiff(thread) : undefined}
            onSaveSettings={client.updateThreadSettings ? superAgent.saveSettings : undefined}
            onClose={() => viewDispatch({ type: "set", patch: { superAgent: false } })}
            swarms={superAgent.swarms}
            swarmsEnabled={superAgent.swarmsEnabled}
            onSetSwarmsEnabled={
              client.setSwarmsEnabled && superAgent.swarmsAvailable ? superAgent.setSwarmsEnabled : undefined
            }
            selectedSwarmId={superAgent.selectedSwarmId}
            swarmDetail={superAgent.swarmDetail}
            onSelectSwarm={superAgent.selectSwarm}
            onChooseSwarmMember={client.selectSwarmMember ? superAgent.chooseSwarmMember : undefined}
            onIntegrateSwarm={client.integrateSwarm ? superAgent.integrateSwarm : undefined}
            onCancelSwarm={client.cancelSwarm ? superAgent.cancelSwarm : undefined}
            loadSwarmPatch={
              client.getSuperTicketDiff ? async (id) => (await client.getSuperTicketDiff!(id)).patch : undefined
            }
          />
        ) : null}

        {views.agent && views.sessions && !views.superAgent ? (
          <SessionSidebar
            sessions={agent.sessions}
            activeSessionId={agent.activeSessionId}
            workingSessionIds={agent.runningSessionIds}
            waitingSessionIds={agent.waitingSessionIds}
            connected={conn.connected}
            onSelect={(sessionId) => void agent.selectSession(sessionId)}
            onNew={() => void agent.createNewSession()}
            onNewWorktree={
              tree.branch && agent.canMerge ? () => void agent.createNewSession({ worktree: true }) : undefined
            }
            onCompare={
              agent.activeSessionId && agent.canCompare
                ? (sessionId) => viewDispatch({ type: "set", patch: { compareWith: sessionId } })
                : undefined
            }
            onRename={agent.canRename ? agent.renameSession : undefined}
            notifications={store.alerts}
            onClose={() => viewDispatch({ type: "set", patch: { sessions: false } })}
          />
        ) : null}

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

        <ExtensionsPanel
          open={views.extensions}
          connected={conn.connected}
          load={client.listExtensions ? () => client.listExtensions!() : undefined}
          onUseSkill={(name) => store.setDraft(`/${name} `)}
          onOpenFile={(path) => store.showFile(path)}
          onClose={() => viewDispatch({ type: "set", patch: { extensions: false } })}
        />

        {views.superAgent ? null : views.agent ? (
          <AgentPanel
            connected={conn.connected}
            connectionState={agent.connectionState}
            sessions={agent.sessions}
            activeSessionId={agent.activeSessionId}
            configOptions={agent.configOptions}
            availableCommands={agent.availableCommands}
            planEntries={agent.planEntries}
            planSlot={
              agent.canEditPlan && (agent.plan || store.planMode) ? (
                <PlanPanel
                  plan={agent.plan}
                  planMode={store.planMode}
                  running={agent.promptRunning}
                  onEdit={agent.editPlan}
                  onComment={agent.commentOnPlan}
                  onRemoveComment={agent.removePlanComment}
                  onRun={() => void store.runPlan()}
                />
              ) : undefined
            }
            timeline={agent.timeline}
            pendingPermission={agent.pendingPermission}
            pendingPermissionCount={agent.pendingPermissionCount}
            usage={agent.usage}
            network={agent.network}
            onNetworkOff={() => void agent.turnNetworkOff()}
            promptRunning={agent.promptRunning}
            agentError={agent.agentError}
            onDismissError={() => agent.setAgentError("")}
            onSelectSession={(sessionId) => void agent.selectSession(sessionId)}
            onNewSession={() => void agent.createNewSession()}
            onChangeConfig={(configId, value) => void agent.changeConfigOption(configId, value)}
            imageInputSupported={agent.imageInputSupported}
            onSendPrompt={(text, images, context) => void agent.submitPrompt(text, images, {}, context)}
            modelHealth={agent.modelHealth}
            onRecheckModel={agent.recheckModel}
            onDryRun={agent.promptRunning ? undefined : store.runDryRun}
            onCancelTurn={agent.cancelTurn}
            onRespondPermission={agent.respondPermission}
            onOpenLocation={store.openAgentLocation}
            onReviewDiff={store.openAgentDiff}
            files={tree.entries}
            mentions={store.mentions}
            draftStore={store.draftStore}
            composerRef={store.composerRef}
            missingKey={store.missingKey}
            onAddKey={store.openApiKeys}
            sandboxImages={sandboxImages}
            onRewindTurn={agent.canRewind ? (turn, scope) => void store.rewindTurn(turn, scope) : undefined}
            onForkTurn={agent.canFork ? (turn, code) => void store.forkTurn(turn, code) : undefined}
            headerExtra={
              agent.activeWorktree ? (
                <button
                  type="button"
                  className="staged-pill"
                  title={`This session works on ${agent.activeWorktree.branch}, in its own worktree. Open Changes to review and merge it.`}
                  onClick={() => store.openChanges()}
                >
                  {agent.activeWorktree.branch.replace(/^agent-forge\/session\//, "⎇ ")}
                  {store.changes.hunkCount ? ` · ${store.changes.hunkCount}` : ""}
                </button>
              ) : store.changes.staged ? (
                <button
                  type="button"
                  className="staged-pill"
                  title="The agent works in a copy of the folder. Open Changes to accept its edits into your folder."
                  onClick={() => store.openChanges()}
                >
                  Staged · {store.changes.hunkCount}
                </button>
              ) : undefined
            }
          />
        ) : null}

        {chatOpen && editorVisible ? (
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
      </div>
    </div>
  );
}
