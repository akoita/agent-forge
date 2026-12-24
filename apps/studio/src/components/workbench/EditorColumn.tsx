import { FileSearch } from "lucide-react";
import { useMemo } from "react";
import { formatChord } from "../../utils/actions";
import { useStudio } from "../../state/StudioContext";
import { ChangesPane } from "../ChangesPane";
import { CodeEditorPane } from "../CodeEditorPane";
import { DiffReviewPane } from "../DiffReviewPane";
import { InlineEditBox, InlineReviewBar } from "../InlineEdit";
import { inlineDiff } from "../../utils/inlineEdit";
import { MarkdownPreview } from "../MarkdownPreview";
import { PreviewPane } from "../PreviewPane";
import { SessionCompare } from "../SessionCompare";
import { TabBar } from "../TabBar";
import { TerminalPanel } from "../TerminalPanel";
import { WelcomeScreen } from "../WelcomeScreen";

/** The column with nothing in it, once the getting-started steps are over. */
function NoFileOpen() {
  return (
    <div className="no-file-open">
      <FileSearch size={20} strokeWidth={1.5} aria-hidden="true" />
      <p>No file open</p>
      <p className="no-file-hint">
        Pick one in Files, press <kbd>{formatChord({ mod: true, key: "p" })}</kbd> to search, or click a path in the
        conversation.
      </p>
    </div>
  );
}

/** Files, diff review or app preview, with the terminal underneath. */
export function EditorColumn({ visible }: { visible: boolean }) {
  const { store, renderers } = useStudio();
  const { editor, views, viewDispatch, layout, agent, conn, sandbox, client } = store;
  const { activeTab, viewMode } = editor;
  const chatOpen = views.agent;
  const compareWith = views.compareWith && agent.activeSessionId && views.compareWith !== agent.activeSessionId
    ? views.compareWith
    : null;
  const titleOf = (id: string) => agent.sessions.find((s) => s.sessionId === id);
  const showsChanges = !compareWith && views.changes && store.changes.enabled;
  const showsDiffs = !showsChanges && views.reviewingDiff && store.allDiffs.length > 0;
  const showsPreview = !showsChanges && !showsDiffs && views.previewOpen && sandbox.preview;
  // Once a conversation has started, the getting-started steps are over.
  const started = chatOpen && Boolean(conn.workspaceRoot) && agent.timeline.length > 0;
  const terminalFills =
    views.terminal &&
    chatOpen &&
    Boolean(conn.workspaceRoot) &&
    !activeTab &&
    !compareWith &&
    !showsChanges &&
    !showsDiffs &&
    !showsPreview;
  const inline = store.inlineEdit;
  const inlineState = inline.state;
  const inlineHere = inlineState.phase !== "idle" && inlineState.target.path === activeTab?.path;
  const diff = useMemo(
    () => (inlineState.phase === "reviewing" ? inlineDiff(inlineState.hunks) : null),
    [inlineState],
  );
  const inlineZone = !inlineHere
    ? null
    : inlineState.phase === "reviewing"
      ? {
          // Below the diff, so it never covers the removed lines.
          line: Math.max(1, ...(diff?.added ?? []), ...(diff?.removed.map((b) => b.afterLine) ?? [])),
          placement: "below" as const,
          heightInPx: 40,
          content: (
            <InlineReviewBar
              state={inlineState}
              onAccept={() => void inline.accept()}
              onReject={() => void inline.reject()}
              onOpenChanges={() => store.openChanges(inlineState.otherFiles[0] ?? null)}
            />
          ),
        }
      : {
          line: inlineState.target.line,
          placement: "above" as const,
          heightInPx: 40,
          content: (
            <InlineEditBox
              key={`${inlineState.target.path}:${inlineState.target.line}`}
              state={inlineState}
              onSubmit={(text) => void inline.submit(text)}
              onCancel={inline.cancel}
            />
          ),
        };

  return (
    <main
      className={`studio-editor-column${chatOpen ? " is-secondary" : ""}`}
      hidden={!visible}
      style={chatOpen ? { flexBasis: `${layout.editorWidth}%` } : undefined}
    >
      {/* A view opened over the files brings its own header, so the tabs step aside. */}
      {editor.tabs.length > 0 && !compareWith && !showsChanges && !showsDiffs && !showsPreview ? (
        <TabBar
          tabs={editor.tabs}
          activePath={editor.activePath}
          saving={editor.saving}
          onSelectTab={(path) => {
            viewDispatch({ type: "showFiles" });
            editor.dispatch({ type: "select", path, line: null });
          }}
          onCloseTab={(path) => editor.dispatch({ type: "close", path })}
          onSaveActive={() => void store.saveActive()}
          onRevertActive={editor.revertActive}
          markdownView={editor.activeIsMarkdown ? editor.markdownView : undefined}
          onMarkdownViewChange={editor.setMarkdownView}
        />
      ) : null}
      {compareWith && agent.activeSessionId ? (
        <SessionCompare
          left={{
            sessionId: agent.activeSessionId,
            title: titleOf(agent.activeSessionId)?.title || "Open session",
            branch: titleOf(agent.activeSessionId)?._meta?.worktreeBranch,
          }}
          right={{
            sessionId: compareWith,
            title: titleOf(compareWith)?.title || "Other session",
            branch: titleOf(compareWith)?._meta?.worktreeBranch,
          }}
          load={store.loadReceipts}
          onOpen={(id) => {
            viewDispatch({ type: "set", patch: { compareWith: null } });
            void agent.selectSession(id);
          }}
          onClose={() => viewDispatch({ type: "set", patch: { compareWith: null } })}
        />
      ) : showsChanges ? (
        <ChangesPane
          files={store.changes.files}
          turns={store.changes.turns}
          loading={store.changes.loading}
          busy={store.changes.busy}
          focusPath={views.changesFocus}
          onReview={(ids, accept) => void store.changes.review(ids, accept)}
          onOpenFile={(path, line) => store.showFile(path, line)}
          onClose={() => viewDispatch({ type: "set", patch: { changes: false } })}
          staged={store.changes.staged}
          workDir={store.changes.workDir}
          onSetStaged={store.changes.canStage ? (on, discard) => void store.changes.setStaged(on, discard) : undefined}
          worktree={
            store.changes.worktreeBranch
              ? {
                  branch: store.changes.worktreeBranch,
                  merging: store.merging,
                  onMerge: agent.canMerge ? () => void store.mergeSession() : undefined,
                  blocked: store.mergeBlocked,
                }
              : null
          }
        />
      ) : showsDiffs ? (
        <DiffReviewPane
          diffs={store.allDiffs}
          activeDiffId={views.activeDiffId}
          applying={conn.applyingDiff}
          onSelectDiff={(id) => viewDispatch({ type: "set", patch: { activeDiffId: id } })}
          onApplyDiff={(diff) =>
            diff.id.startsWith("super:")
              ? store.superAgent.apply(diff.toolCallId, [diff.path])
              : store.writeDiff(diff, true)
          }
          onUndoDiff={(diff) => (diff.id.startsWith("super:") ? undefined : store.writeDiff(diff, false))}
          onClose={() => viewDispatch({ type: "set", patch: { reviewingDiff: false } })}
          diffRenderer={renderers.diffRenderer}
        />
      ) : showsPreview && sandbox.preview ? (
        <PreviewPane
          target={sandbox.preview}
          ports={sandbox.ports}
          onSelectPort={(p) => void sandbox.openPreview(p)}
          onClose={() => viewDispatch({ type: "set", patch: { previewOpen: false } })}
        />
      ) : terminalFills ? null : (
        <>
          {activeTab?.diskContent !== undefined ? (
            <div className="disk-conflict-bar" role="alert">
              <span>{activeTab.path} changed on disk while you have unsaved edits.</span>
              <button
                type="button"
                className="btn-secondary"
                onClick={() => editor.dispatch({ type: "resolveConflict", path: activeTab.path, useDisk: true })}
              >
                Load disk version
              </button>
              <button
                type="button"
                className="btn-secondary"
                onClick={() => editor.dispatch({ type: "resolveConflict", path: activeTab.path, useDisk: false })}
              >
                Keep my edits
              </button>
            </div>
          ) : null}
          <div className={`editor-split is-${viewMode}`}>
            {!activeTab && started ? (
              <NoFileOpen />
            ) : !activeTab ? (
              <WelcomeScreen
                connected={conn.connected}
                connecting={conn.connecting}
                workspaceRoot={conn.workspaceRoot}
                modelHealth={agent.modelHealth}
                onOpenFolder={
                  conn.canOpenFolder ? () => viewDispatch({ type: "set", patch: { folderPicker: true } }) : undefined
                }
                onStartScratch={
                  store.startScratch
                    ? () => void store.startScratch?.().catch((err) => store.notices.reportError(err, "Failed to start a conversation."))
                    : undefined
                }
                onDryRun={agent.activeSessionId && !agent.promptRunning ? store.runDryRun : undefined}
                onFocusPrompt={store.focusPrompt}
              />
            ) : viewMode !== "preview" ? (
              <CodeEditorPane
                path={activeTab.path}
                value={activeTab.content}
                language={activeTab.language}
                diagnostics={store.activeDiagnostics}
                focusLine={editor.focusLine}
                onChange={(content) => editor.dispatch({ type: "edit", path: activeTab.path, content })}
                onSave={() => void store.saveActive()}
                editorRenderer={renderers.editorRenderer}
                onScrollRatio={viewMode === "split" ? editor.setScrollRatio : undefined}
                agentLines={store.attribution.marks}
                onShowReceipt={store.showReceipt}
                onSelectionChange={(sel) => store.setEditorSelection(sel ? { path: activeTab.path, ...sel } : null)}
                onAgentAction={agent.activeSessionId ? store.runAgentAction : undefined}
                inlineZone={inlineZone}
                inlineDiff={inlineHere ? diff : null}
                onInlineAccept={() => void inline.accept()}
                onInlineReject={() => void inline.reject()}
              />
            ) : null}
            {activeTab && viewMode !== "edit" ? (
              <MarkdownPreview
                path={activeTab.path}
                source={activeTab.content}
                imageUrl={client.imageUrl?.bind(client)}
                onOpenFile={(target) => void editor.openFile(target)}
                scrollRatio={viewMode === "split" ? editor.scrollRatio : null}
              />
            ) : null}
          </div>
        </>
      )}
      <TerminalPanel
        // One terminal per folder: a conversation without a project has its own.
        key={conn.workspaceRoot}
        open={views.terminal}
        fill={terminalFills}
        onReauthenticate={client.reauthenticate?.bind(client)}
        connected={conn.connected}
        wsUrl={store.client.terminalUrl?.()}
        webSocketFactory={renderers.terminalWsFactory}
        onClose={() => viewDispatch({ type: "set", patch: { terminal: false } })}
        onReadText={store.setTerminalReader}
      />
    </main>
  );
}
