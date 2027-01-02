import { useMemo, useRef } from "react";
import { sidePanelOpen } from "../../state/views";
import { useStudio } from "../../state/StudioContext";
import { EDITOR_WIDTH_MAX } from "../../state/useStudioCommands";
import { DEFAULT_LAYOUT, type SandboxImageClient } from "../../types/workspace";
import { ActivityBar } from "../ActivityBar";
import { SCRATCH_AGENT_HINT, SCRATCH_INTRO, SCRATCH_STARTERS } from "../AgentPanel";
import { PlanPanel } from "../PlanPanel";
import { ChatPanel } from "../ChatPanel";
import { FileExplorer } from "../FileExplorer";
import { ExtensionsPanel } from "../ExtensionsPanel";
import { MemoryPanel } from "../MemoryPanel";
import { OpenProject } from "../OpenProject";
import { PullRequestDialog } from "../PullRequestDialog";
import { ResizeHandle } from "../ResizeHandle";
import { SessionSidebar } from "../SessionSidebar";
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
  const chatOpen = views.agent;
  // One side panel at a time: the file tree gives way to the panel opened over it.
  const filesShown = !layout.explorerCollapsed && !sidePanelOpen(views);
  const editorVisible =
    !chatOpen ||
    layout.focus === "editor" ||
    editor.tabs.length > 0 ||
    views.reviewingDiff ||
    views.changes ||
    views.previewOpen ||
    Boolean(views.compareWith) ||
    views.terminal;

  // Every panel works on a folder, so until one is open only the welcome page shows.
  if (conn.connected && conn.canOpenFolder && !conn.workspaceRoot && !store.scratch) {
    return (
      <div className="studio-body">
        {layout.activityHidden ? null : (
          <ActivityBar actions={actions} pressed={{}} expanded={layout.activityExpanded} />
        )}
        <div className="studio-main" ref={mainRowRef}>
          <EditorColumn visible />
        </div>
      </div>
    );
  }

  return (
    <div className="studio-body">
      {layout.activityHidden ? null : (
      <ActivityBar
        actions={actions}
        pressed={{
          "view.explorer": filesShown,
          "view.agent": views.agent,
          "view.sessions": views.sessions && views.agent,
          "view.memory": views.memory,
          "view.extensions": views.extensions,
        }}
        live={{ "view.agent": superAgent.workingCount }}
        expanded={layout.activityExpanded}
        badges={{
          "view.agent": superAgent.waitingCount,
          "view.sessions": agent.waitingSessionIds.length,
        }}
      />
      )}
      <div className="studio-main" ref={mainRowRef}>
        {/* Hidden rather than closed, so the folders you opened stay open. */}
        <FileExplorer
          hidden={!filesShown}
          width={layout.explorerWidth}
          entries={tree.entries}
          activePath={editor.activePath}
          dirtyPaths={editor.dirtyPaths}
          gitStatusMap={tree.gitStatusMap}
          onSelectFile={(path) => store.showFile(path)}
        />
        {filesShown ? (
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
        ) : null}

        {views.agent && views.sessions ? (
          <SessionSidebar
            sessions={agent.sessions}
            activeSessionId={agent.activeSessionId}
            workingSessionIds={agent.runningSessionIds}
            waitingSessionIds={agent.waitingSessionIds}
            connected={conn.connected}
            onSelect={(sessionId) => void agent.selectSession(sessionId)}
            onNew={() => void agent.createNewSession()}
            onNewWorktree={
              tree.branch && agent.canMerge && !store.scratch ? () => void agent.createNewSession({ worktree: true }) : undefined
            }
            onCompare={
              agent.activeSessionId && agent.canCompare
                ? (sessionId) => viewDispatch({ type: "set", patch: { compareWith: sessionId } })
                : undefined
            }
            onRename={agent.canRename ? agent.renameSession : undefined}
            onArchive={agent.canArchive ? (id, archived) => void agent.archiveSession(id, archived) : undefined}
            onDelete={agent.canDelete ? (id) => void store.deleteSession(id) : undefined}
            onMove={
              store.canMove
                ? (id) => viewDispatch({ type: "set", patch: { folderPicker: true, movingSession: id } })
                : undefined
            }
            ownFolders={store.scratch}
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
          connections={client.connections}
          onUseSkill={(name) => store.setDraft(`/${name} `)}
          onOpenFile={(path) => store.showFile(path)}
          onClose={() => viewDispatch({ type: "set", patch: { extensions: false } })}
        />

        {views.agent ? (
          <ChatPanel
            scratch={store.scratch}
            threadPaneWidth={layout.threadPaneWidth}
            onThreadPaneWidthChange={(value) => updateLayout({ threadPaneWidth: value })}
            chat={{
              connected: conn.connected,
              connectionState: agent.connectionState,
              sessions: agent.sessions.filter(
                (info) => !info._meta?.archived || info.sessionId === agent.activeSessionId,
              ),
              activeSessionId: agent.activeSessionId,
              configOptions: agent.configOptions,
              availableCommands: agent.availableCommands,
              planEntries: agent.planEntries,
              planSlot: agent.canEditPlan && (agent.plan || store.planMode) ? (
                <PlanPanel
                  plan={agent.plan}
                  planMode={store.planMode}
                  running={agent.promptRunning}
                  onEdit={agent.editPlan}
                  onComment={agent.commentOnPlan}
                  onRemoveComment={agent.removePlanComment}
                  onRun={() => void store.runPlan()}
                />
              ) : undefined,
              timeline: agent.timeline,
              pendingPermission: agent.pendingPermission,
              pendingPermissionCount: agent.pendingPermissionCount,
              presence: agent.presence,
              watching: agent.watching,
              onTakeOver: () => void agent.takeOver(),
              usage: agent.usage,
              network: agent.network,
              onNetworkOff: () => void agent.turnNetworkOff(),
              promptRunning: agent.promptRunning,
              agentError: agent.agentError,
              onDismissError: () => agent.setAgentError(""),
              onSelectSession: (sessionId) => void agent.selectSession(sessionId),
              onNewSession: () => void agent.createNewSession(),
              onChangeConfig: (configId, value) => void agent.changeConfigOption(configId, value),
              imageInputSupported: agent.imageInputSupported,
              onSendPrompt: (text, images, context, role) => void agent.submitPrompt(text, images, { role }, context),
              modelHealth: agent.modelHealth,
              onRecheckModel: agent.recheckModel,
              onDryRun: agent.promptRunning ? undefined : store.runDryRun,
              onCancelTurn: agent.cancelTurn,
              onRespondPermission: agent.respondPermission,
              onOpenLocation: store.openAgentLocation,
              onReviewDiff: store.openAgentDiff,
              files: tree.entries,
              mentions: store.mentions,
              draftStore: store.draftStore,
              composerRef: store.composerRef,
              missingKey: store.missingKey,
              onAddKey: store.openApiKeys,
              keylessProviders: store.keylessProviders,
              sandboxImages: sandboxImages,
              onRewindTurn: agent.canRewind ? (turn, scope) => void store.rewindTurn(turn, scope) : undefined,
              onReadHeldFiles: agent.readHeldFiles,
              onHeldFiles: agent.canAnswerHeldFiles ? agent.answerHeldFiles : undefined,
              onForkTurn: agent.canFork ? (turn, code) => void store.forkTurn(turn, code) : undefined,
              headerExtra: agent.activeWorktree ? (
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
              ) : undefined,
              ...(store.scratch
                ? {
                    starterPrompts: SCRATCH_STARTERS,
                    emptyIntro: SCRATCH_INTRO,
                    agentHint: SCRATCH_AGENT_HINT,
                    dryRunIntro: false,
                    emptyFooter: (
                      <OpenProject
                        recent={store.host?.recent ?? []}
                        onOpenFolder={() => viewDispatch({ type: "set", patch: { folderPicker: true } })}
                        onOpenRecent={(root) =>
                          void store
                            .openWorkspace(root, false)
                            .catch((err) => store.notices.reportError(err, "Failed to open the folder."))
                        }
                      />
                    ),
                  }
                : {}),
              turnRole: agent.turnRole,
              onTurnRoleChange: agent.setTurnRole,
            }}
            threads={superAgent.threads}
            counts={superAgent.counts}
            settings={superAgent.settings}
            selectedThreadId={superAgent.selectedThreadId}
            threadDetail={superAgent.detail}
            busy={superAgent.busy}
            integrations={superAgent.integrations}
            modelLabel={["provider", "model"]
              .map((id) => agent.configOptions.find((opt) => opt.id === id)?.currentValue)
              .filter(Boolean)
              .join(" / ")}
            onSelectThread={superAgent.selectThread}
            onMessageThread={superAgent.message}
            onWithdrawMessage={client.withdrawMessage ? superAgent.withdrawMessage : undefined}
            onApproveThread={client.approveThread ? superAgent.approve : undefined}
            onAnswerHostRequest={client.answerHostRequest ? superAgent.answerHostRequest : undefined}
            inbox={superAgent.inbox}
            onAnswerInbox={client.resolveInboxItem ? (id, decision, done) => void superAgent.resolveInbox(id, decision, done) : undefined}
            onAssignInbox={client.assignInboxItem ? (id, owners) => void superAgent.assignInbox(id, owners) : undefined}
            onFixInbox={client.fixInboxItem ? (id) => void superAgent.fixInbox(id) : undefined}
            issueReports={superAgent.issueReports}
            onAnswerIssueReport={
              client.answerIssueReport ? (report, post) => void superAgent.answerIssueReport(report, post) : undefined
            }
            onRetryThread={
              client.retryThread
                ? (id, model, fresh) => {
                    // Keep the chat's model chip, and later runs, on the model picked here.
                    if (model) void agent.changeConfigOption("model", model);
                    void superAgent.retry(id, model, fresh);
                  }
                : undefined
            }
            onCancelThread={client.cancelThread ? superAgent.cancel : undefined}
            onIntegrateThread={client.integrateThread ? (id) => void superAgent.integrate(id) : undefined}
            onOpenThreadPullRequest={
              client.getPullRequestText ? (id) => void superAgent.preparePullRequest(id) : undefined
            }
            onSignInForPullRequest={client.signInAndOpenPullRequest ? superAgent.signInAndOpenPullRequest : undefined}
            onApplyThread={client.applyThread ? (id) => void superAgent.apply(id) : undefined}
            batch={superAgent.batch}
            onApplyThreads={
              client.applyThreads ? (ids, skipCheck) => void superAgent.applyAll(ids, skipCheck) : undefined
            }
            onReviewThreads={
              client.getSuperTicketDiff ? (list) => void superAgent.reviewThreadsDiff(list) : undefined
            }
            onUndoApplyThreads={client.undoApplyThreads ? () => void superAgent.undoApply() : undefined}
            onResolveThread={client.resolveThread ? (id) => void superAgent.resolve(id) : undefined}
            onApplyThreadWithMarkers={
              client.applyThread ? (id) => void superAgent.apply(id, undefined, true) : undefined
            }
            onRecheckThread={client.recheckThread ? superAgent.recheck : undefined}
            onUseEarlierResult={client.useEarlierResult ? superAgent.takeEarlierResult : undefined}
            onPull={client.pullBranch ? () => void superAgent.pull() : undefined}
            folder={superAgent.folder}
            onMakeGitRepository={
              client.makeGitRepository ? () => void superAgent.makeGitRepository() : undefined
            }
            onReviewThreadDiff={client.getSuperTicketDiff ? (thread) => void superAgent.reviewThreadDiff(thread) : undefined}
            settingsAsked={superAgent.settingsAsked}
            onSettingsShown={() => superAgent.setSettingsAsked(false)}
            onSaveSettings={client.updateThreadSettings ? superAgent.saveSettings : undefined}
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
      {superAgent.pullRequest ? (
        <PullRequestDialog
          key={superAgent.pullRequest.threadId}
          text={superAgent.pullRequest.text}
          busy={superAgent.busy}
          onOpen={(text) => void superAgent.openPullRequest(superAgent.pullRequest!.threadId, text)}
          onClose={superAgent.closePullRequest}
        />
      ) : null}
    </div>
  );
}
