import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ArrowLeft, X } from "lucide-react";
import type {
  InboxEntry,
  IssueReport,
  OnReady,
  SuperSwarm,
  SuperThread,
  SuperThreadDetail,
  SwarmCandidate,
  SwarmDetailResponse,
  ThreadBatch,
  ThreadFolder,
  GitHubSignInChoice,
  ThreadIntegration,
  ThreadNetwork,
  ThreadSettings,
  ThreadStatus,
} from "../types/workspace";
import { AgentPanel, type AgentPanelProps, type StarterPrompt } from "./AgentPanel";
import { NeedsYou } from "./NeedsYou";
import {
  cardsAfterReply,
  statusLook,
  ThreadCard,
  ThreadList,
  ThreadsMenu,
  ThreadsToggle,
  ThreadUpdate,
  ThreadView,
  threadIdOf,
  type ThreadComposerProps,
  type ThreadsTab,
} from "./SuperAgentPanel";
import { SwarmCard, SwarmsPanel, SwarmView, swarmIdOf } from "./SwarmCard";
import { OpenThreadSettings, type ThreadSettingsPart } from "./ThreadSettingsLink";
import { ThreadSettingsPanel } from "./ThreadSettingsPanel";
import type { ToolCallEntry } from "./ToolCallCard";

/** Starting points for an empty conversation with the Super-Agent. */
const SUPER_STARTERS: StarterPrompt[] = [
  {
    label: "Improve three things at once",
    text: "Find three small improvements in this project, and make each one in its own thread, with a test.",
  },
  {
    label: "Fix failing tests",
    text: "Run the tests in a thread, then start one thread per failing area to fix it.",
  },
  {
    label: "Review the codebase",
    text: "Start a review thread that lists the three riskiest parts of this codebase.",
  },
  { label: "What is going on?", text: "Give me a status of every thread and what needs me." },
];

/** The same without a project: there is no code to split yet. */
const SUPER_SCRATCH_STARTERS: StarterPrompt[] = [
  {
    label: "Build a small website",
    text: "Make a small recipe website: one thread for the recipe page, one for a shopping list and one for a weekly meal planner.",
  },
  {
    label: "Try three designs",
    text: "Make three different designs of a landing page for a neighbourhood bakery, one thread each, so I can pick one.",
  },
];

export interface ChatPanelProps {
  /** The conversation belongs to no project. */
  scratch?: boolean;
  /** The conversation, rendered with the Agent panel. */
  chat: AgentPanelProps;
  threads: SuperThread[];
  counts: Partial<Record<ThreadStatus, number>>;
  settings: ThreadSettings | null;
  selectedThreadId: string | null;
  threadDetail: SuperThreadDetail | null;
  /** Width of the open-thread pane beside the chat, percent; saved with the layout. */
  threadPaneWidth?: number;
  onThreadPaneWidthChange?: (width: number) => void;
  busy: boolean;
  /** Integrate calls that did not merge, or merged with a note, by thread id. */
  integrations?: Record<string, ThreadIntegration>;
  modelLabel: string;
  onSelectThread: (id: string | null) => void;
  onMessageThread: (id: string, text: string) => Promise<void> | void;
  onWithdrawMessage?: (id: string, text: string) => void;
  onApproveThread?: (id: string) => void;
  /** Allow or decline a running thread's request to reach named hosts. */
  onAnswerHostRequest?: (id: string, allow: boolean, requestId: string) => void;
  /** Decisions the Super-Agent waits on that no thread card asks for (#564). */
  inbox?: InboxEntry[];
  issueReports?: IssueReport[];
  onAnswerIssueReport?: (report: IssueReport, post: boolean) => void;
  onAnswerInbox?: (itemId: string, decision: "approve" | "reject", done: string) => void;
  onFixInbox?: (itemId: string) => void;
  onAssignInbox?: (itemId: string, owners: string[]) => void;
  onRetryThread?: (id: string, model?: string, fresh?: boolean) => void;
  onCancelThread?: (id: string) => void;
  onIntegrateThread?: (id: string) => void;
  onOpenThreadPullRequest?: (id: string) => void;
  onSignInForPullRequest?: (id: string, choice: GitHubSignInChoice) => Promise<void>;
  /** Apply a thread's change to your files as uncommitted edits. */
  onApplyThread?: (id: string) => void;
  /** The last threads applied together, for its progress and Undo. */
  batch?: ThreadBatch | null;
  /** Apply several finished threads to your files together. */
  onApplyThreads?: (ids: string[], skipCheck?: boolean) => void;
  onReviewThreads?: (threads: SuperThread[]) => void;
  onUndoApplyThreads?: () => void;
  /** After a clash: the thread merges your files in and resolves it. */
  onResolveThread?: (id: string) => void;
  /** After a clash: apply with conflict markers for you to fix. */
  onApplyThreadWithMarkers?: (id: string) => void;
  /** After a failed rerun: go back to the earlier finished work. */
  onUseEarlierResult?: (id: string) => void;
  /** After a failed check: run only the check again, on the change the thread kept. */
  onRecheckThread?: (id: string) => void;
  /** Fast-forward your branch after a thread's pull request merged. */
  onPull?: () => void;
  /** Whether the folder is a git repo with a GitHub remote. */
  folder?: ThreadFolder | null;
  /** Turn a plain folder into a git repository with a first commit. */
  onMakeGitRepository?: () => void;
  onReviewThreadDiff?: (thread: SuperThread) => void;
  /** The thread settings were asked for from outside the chat, such as the action list. */
  settingsAsked?: boolean;
  onSettingsShown?: () => void;
  onSaveSettings?: (
    verifyCommand: string | null,
    onReady: OnReady,
    network?: ThreadNetwork,
  ) => Promise<void> | void;
  /** Swarms of the folder (RFC-007), empty when swarms are off. */
  swarms?: SuperSwarm[];
  /** Whether swarms are on in this folder. */
  swarmsEnabled?: boolean;
  /** Turn swarms on or off for this folder; absent when the bridge has no swarms. */
  onSetSwarmsEnabled?: (enabled: boolean) => void;
  selectedSwarmId?: string | null;
  swarmDetail?: SwarmDetailResponse | null;
  onSelectSwarm?: (id: string | null) => void;
  onChooseSwarmMember?: (swarmId: string, threadId: string) => void;
  onIntegrateSwarm?: (swarmId: string) => void;
  onCancelSwarm?: (swarmId: string) => void;
  /** A member's unified patch, for the compare view. */
  loadSwarmPatch?: (threadId: string) => Promise<string>;
}

/**
 * The chat: one conversation where each prompt goes to the Agent, in your
 * folder, or to the Super-Agent, whose threads show as cards under it and open
 * beside it (ADR-058).
 */
export function ChatPanel({
  scratch = false,
  chat,
  threads,
  counts,
  settings,
  selectedThreadId,
  threadDetail,
  busy,
  integrations = {},
  modelLabel,
  onSelectThread,
  onMessageThread,
  onWithdrawMessage,
  onApproveThread,
  onAnswerHostRequest,
  threadPaneWidth,
  onThreadPaneWidthChange,
  inbox = [],
  issueReports = [],
  onAnswerIssueReport,
  onAnswerInbox,
  onFixInbox,
  onAssignInbox,
  onRetryThread,
  onCancelThread,
  onIntegrateThread,
  onOpenThreadPullRequest,
  onSignInForPullRequest,
  onApplyThread,
  batch,
  onApplyThreads,
  onReviewThreads,
  onUndoApplyThreads,
  onResolveThread,
  onApplyThreadWithMarkers,
  onUseEarlierResult,
  onRecheckThread,
  onPull,
  folder,
  onMakeGitRepository,
  onReviewThreadDiff,
  onSaveSettings,
  settingsAsked = false,
  onSettingsShown,
  swarms = [],
  swarmsEnabled = false,
  onSetSwarmsEnabled,
  selectedSwarmId = null,
  swarmDetail = null,
  onSelectSwarm,
  onChooseSwarmMember,
  onIntegrateSwarm,
  onCancelSwarm,
  loadSwarmPatch,
}: ChatPanelProps) {
  const [menuTab, setMenuTab] = useState<ThreadsTab | null>(null);
  // The part of the settings a link asked for, until the menu shows something else.
  const [settingsPart, setSettingsPart] = useState<{ part?: ThreadSettingsPart } | null>(null);
  const showMenu = useCallback((tab: ThreadsTab | null) => {
    setSettingsPart(null);
    setMenuTab(tab);
  }, []);
  const openSettings = useCallback((part?: ThreadSettingsPart) => {
    setSettingsPart({ part });
    setMenuTab("settings");
  }, []);
  useEffect(() => {
    if (!settingsAsked) return;
    openSettings();
    onSettingsShown?.();
  }, [onSettingsShown, openSettings, settingsAsked]);
  // Threads open as tabs beside the chat, so several stay one click away.
  const [openIds, setOpenIds] = useState<string[]>([]);
  useEffect(() => {
    if (!selectedThreadId) return;
    setOpenIds((prev) => (prev.includes(selectedThreadId) ? prev : [...prev, selectedThreadId]));
  }, [selectedThreadId]);
  const closeTab = useCallback(
    (id: string) => {
      const index = openIds.indexOf(id);
      const rest = openIds.filter((other) => other !== id);
      setOpenIds(rest);
      if (id === selectedThreadId) onSelectThread(rest[Math.min(index, rest.length - 1)] ?? null);
    },
    [onSelectThread, openIds, selectedThreadId],
  );
  // Another conversation starts without the menu and the threads opened from the last one.
  const chatId = chat.activeSessionId;
  const lastChatId = useRef(chatId);
  useEffect(() => {
    const before = lastChatId.current;
    lastChatId.current = chatId;
    if (!before || before === chatId) return;
    showMenu(null);
    setOpenIds([]);
    onSelectThread(null);
  }, [chatId, onSelectThread, showMenu]);
  const threadComposer: ThreadComposerProps = {
    configOptions: chat.configOptions,
    onChangeConfig: chat.onChangeConfig,
    modelHealth: chat.modelHealth,
    keylessProviders: chat.keylessProviders,
    files: chat.files,
    mentions: chat.mentions,
    draftStore: chat.draftStore,
  };
  const selected = threads.find((t) => t.id === selectedThreadId) ?? null;
  const detail = threadDetail && threadDetail.id === selectedThreadId ? threadDetail : null;
  const modelOption = chat.configOptions.find((opt) => opt.id === "model");

  const turnRole = chat.turnRole ?? "agent";
  const supervising = turnRole === "supervisor";
  /** The Super-Agent has a part in this conversation, or is about to. */
  const supervised = useMemo(
    () => supervising || chat.timeline.some((entry) => entry.kind === "user" && entry.role === "supervisor"),
    [chat.timeline, supervising],
  );

  // One thread control in the top bar; the list, the swarms and the settings share the menu it opens.
  const showSwarms = Boolean(onSelectSwarm) && ((supervised && Boolean(onSetSwarmsEnabled)) || swarms.length > 0);
  const menuParts: Partial<Record<ThreadsTab, ReactNode>> = {
    threads:
      threads.length > 0 ? (
        <ThreadList threads={threads} selectedId={selectedThreadId} onSelect={(id) => onSelectThread(id)} />
      ) : undefined,
    swarms:
      showSwarms && onSelectSwarm ? (
        <SwarmsPanel
          swarms={swarms}
          enabled={swarmsEnabled}
          selectedId={selectedSwarmId}
          onSelect={(id) => onSelectSwarm(id === selectedSwarmId ? null : id)}
          onSetEnabled={onSetSwarmsEnabled}
        />
      ) : undefined,
    settings:
      onSaveSettings && (supervised || threads.length > 0) ? (
        <ThreadSettingsPanel
          settings={settings}
          modelLabel={modelLabel}
          onSave={onSaveSettings}
          onClose={() => showMenu(null)}
          show={settingsPart}
        />
      ) : undefined,
  };
  const firstPart = (["threads", "swarms", "settings"] as const).find((part) => menuParts[part]);
  const openPart = menuTab && (menuParts[menuTab] ? menuTab : (firstPart ?? null));
  const headerMiddle = firstPart ? (
    <ThreadsToggle
      total={threads.length}
      waiting={(counts.needs_you ?? 0) + inbox.length + issueReports.length}
      working={(counts.running ?? 0) + (counts.checking ?? 0)}
      open={openPart !== null}
      onToggle={() => showMenu(openPart ? null : firstPart)}
    />
  ) : null;

  const topSlot = (
    <>
      {supervising && folder && !folder.git && !scratch ? (
        <div className="folder-not-git" role="note">
          {folder.too_big ? (
            <p>
              <strong>This folder has too many files to copy for threads.</strong> Make it a git repository so
              threads can work here, or open a smaller folder.
            </p>
          ) : (
            <p>
              <strong>This folder is not a git repository.</strong> Threads work on a private copy kept
              outside it. Bring their work in with <em>Apply</em>.
              {folder.skipped_count ? (
                <span className="folder-skipped" title={(folder.skipped ?? []).join("\n")}>
                  {` Not in the copy: ${(folder.skipped ?? []).slice(0, 3).join(", ")}`}
                  {folder.skipped_count > 3 ? ` and ${folder.skipped_count - 3} more` : ""}.
                </span>
              ) : null}
              {folder.repositories_count ? (
                <span className="folder-skipped" title={(folder.repositories ?? []).join("\n")}>
                  {` Copied without their git history: ${(folder.repositories ?? []).slice(0, 3).join(", ")}`}
                  {folder.repositories_count > 3 ? ` and ${folder.repositories_count - 3} more` : ""}.
                </span>
              ) : null}
            </p>
          )}
          {onMakeGitRepository ? (
            <button
              type="button"
              className={folder.too_big ? "super-btn super-btn-primary" : "super-btn"}
              title="Run git init and commit the folder's files, so Merge and pull requests work too."
              onClick={onMakeGitRepository}
            >
              Make it a git repository
            </button>
          ) : null}
        </div>
      ) : null}
      {openPart ? (
        <ThreadsMenu
          tab={openPart}
          onTab={showMenu}
          onClose={() => showMenu(null)}
          counts={counts}
          unchecked={threads.filter((t) => t.status === "ready" && t.unchecked).length}
          parts={menuParts}
          swarmsEnabled={swarmsEnabled}
        />
      ) : null}
      {onAnswerInbox ? (
        <NeedsYou
          items={inbox}
          reports={issueReports}
          onAnswerReport={onAnswerIssueReport}
          busy={busy}
          onAnswer={onAnswerInbox}
          onFix={onFixInbox}
          onAssign={onAssignInbox}
          onOpenThread={(id) => onSelectThread(id)}
        />
      ) : null}
    </>
  );

  const actions = useCallback(
    (thread: SuperThread) => ({
      onOpen: () => onSelectThread(thread.id),
      onApprove: onApproveThread ? () => onApproveThread(thread.id) : undefined,
      onRecheck: onRecheckThread ? () => onRecheckThread(thread.id) : undefined,
      onUseEarlierResult: onUseEarlierResult ? () => onUseEarlierResult(thread.id) : undefined,
      onReviewDiff: onReviewThreadDiff ? () => onReviewThreadDiff(thread) : undefined,
      onIntegrate: onIntegrateThread ? () => onIntegrateThread(thread.id) : undefined,
      onOpenPullRequest: onOpenThreadPullRequest ? () => onOpenThreadPullRequest(thread.id) : undefined,
      onSignIn: onSignInForPullRequest
        ? (choice: GitHubSignInChoice) => onSignInForPullRequest(thread.id, choice)
        : undefined,
      onApply: onApplyThread ? () => onApplyThread(thread.id) : undefined,
      onPull,
      folder,
      onResolve: onResolveThread ? () => onResolveThread(thread.id) : undefined,
      onApplyMarked: onApplyThreadWithMarkers ? () => onApplyThreadWithMarkers(thread.id) : undefined,
    }),
    [
      folder,
      onApplyThread,
      onApproveThread,
      onUseEarlierResult,
      onRecheckThread,
      onApplyThreadWithMarkers,
      onIntegrateThread,
      onOpenThreadPullRequest,
      onSignInForPullRequest,
      onPull,
      onResolveThread,
      onReviewThreadDiff,
      onSelectThread,
    ],
  );
  const byId = useMemo(() => new Map(threads.map((t) => [t.id, t])), [threads]);
  const swarmsById = useMemo(() => new Map(swarms.map((s) => [s.id, s])), [swarms]);

  // A started thread or swarm shows as a live card where the Super-Agent started it.
  const renderToolCall = useCallback(
    (entry: ToolCallEntry): ReactNode | null => {
      if (entry.title === "start_swarm") {
        const swarm = swarmsById.get(swarmIdOf(entry));
        if (!swarm) return null;
        return (
          <SwarmCard
            swarm={swarm}
            busy={busy}
            onOpen={() => onSelectSwarm?.(swarm.id)}
            onOpenThread={(id) => onSelectThread(id)}
            onCancel={onCancelSwarm ? () => onCancelSwarm(swarm.id) : undefined}
          />
        );
      }
      if (entry.title !== "start_thread") return null;
      const thread = byId.get(threadIdOf(entry));
      if (!thread) return null;
      return (
        <ThreadCard
          thread={thread}
          busy={busy}
          integration={integrations[thread.id]}
          {...actions(thread)}
        />
      );
    },
    [actions, busy, byId, integrations, onCancelSwarm, onSelectSwarm, onSelectThread, swarmsById],
  );

  const shownInline = useMemo(
    () =>
      new Set(
        chat.timeline
          .filter((entry): entry is ToolCallEntry => entry.kind === "tool" && entry.title === "start_thread")
          .map(threadIdOf)
          .filter((id) => byId.has(id)),
      ),
    [byId, chat.timeline],
  );
  // The Super-Agent's reply reads first, then the cards of what it started (#459).
  const timeline = useMemo(
    () =>
      cardsAfterReply(
        chat.timeline,
        (entry) => entry.title === "start_thread" || entry.title === "start_swarm",
      ),
    [chat.timeline],
  );

  const timelineFooter = chat.promptRunning || !supervised ? null : (
    <ThreadUpdate
      threads={threads}
      chatId={chat.activeSessionId}
      shownInline={shownInline}
      busy={busy}
      integrations={integrations}
      actions={actions}
      folder={folder}
      batch={batch}
      onApplyAll={onApplyThreads}
      onReviewAll={onReviewThreads}
      onUndoApply={onUndoApplyThreads}
    />
  );

  const selectedSwarm = selectedSwarmId ? (swarmsById.get(selectedSwarmId) ?? null) : null;
  const swarmView = selectedSwarmId ? (
    <SwarmView
      detail={swarmDetail && swarmDetail.swarm.id === selectedSwarmId ? swarmDetail : null}
      summary={selectedSwarm}
      busy={busy}
      onBack={() => onSelectSwarm?.(null)}
      onChoose={onChooseSwarmMember ? (tid) => onChooseSwarmMember(selectedSwarmId, tid) : undefined}
      onIntegrate={onIntegrateSwarm ? () => onIntegrateSwarm(selectedSwarmId) : undefined}
      onCancel={onCancelSwarm ? () => onCancelSwarm(selectedSwarmId) : undefined}
      onOpenThread={(id) => onSelectThread(id)}
      onReviewDiff={
        onReviewThreadDiff
          ? (c: SwarmCandidate) => onReviewThreadDiff({ ...(byId.get(c.thread_id) as SuperThread), id: c.thread_id, title: c.title })
          : undefined
      }
      loadPatch={loadSwarmPatch}
    />
  ) : undefined;

  const threadView = selectedThreadId ? (
    <ThreadView
      key={selectedThreadId}
      thread={detail}
      summary={selected}
      busy={busy}
      integration={integrations[selectedThreadId]}
      composer={threadComposer}
      onMessage={(text) => onMessageThread(selectedThreadId, text)}
      onWithdrawMessage={onWithdrawMessage ? (text) => onWithdrawMessage(selectedThreadId, text) : undefined}
      onApprove={onApproveThread ? () => onApproveThread(selectedThreadId) : undefined}
      onAnswerHostRequest={
        onAnswerHostRequest
          ? (allow, requestId) => onAnswerHostRequest(selectedThreadId, allow, requestId)
          : undefined
      }
      onCancel={onCancelThread ? () => onCancelThread(selectedThreadId) : undefined}
      onIntegrate={onIntegrateThread ? () => onIntegrateThread(selectedThreadId) : undefined}
      onOpenPullRequest={onOpenThreadPullRequest ? () => onOpenThreadPullRequest(selectedThreadId) : undefined}
      onSignIn={onSignInForPullRequest ? (choice) => onSignInForPullRequest(selectedThreadId, choice) : undefined}
      onApply={onApplyThread ? () => onApplyThread(selectedThreadId) : undefined}
      onRecheck={onRecheckThread ? () => onRecheckThread(selectedThreadId) : undefined}
      onUseEarlierResult={onUseEarlierResult ? () => onUseEarlierResult(selectedThreadId) : undefined}
      onPull={onPull}
      folder={folder}
      onResolve={onResolveThread ? () => onResolveThread(selectedThreadId) : undefined}
      onApplyMarked={
        onApplyThreadWithMarkers ? () => onApplyThreadWithMarkers(selectedThreadId) : undefined
      }
      onReviewDiff={
        onReviewThreadDiff && selected ? () => onReviewThreadDiff(selected) : undefined
      }
      onRetry={onRetryThread ? (model, fresh) => onRetryThread(selectedThreadId, model, fresh) : undefined}
      models={modelOption?.options}
      currentModel={modelOption?.currentValue ?? ""}
    />
  ) : null;
  const threadPanel =
    swarmView || openIds.length === 0 ? undefined : (
      <div className="thread-tabs-pane">
        <div className="thread-tabs" role="tablist" aria-label="Open threads">
          <button
            type="button"
            className="super-btn super-btn-quiet thread-tabs-back"
            title="Close the threads and go back to the chat"
            onClick={() => {
              setOpenIds([]);
              onSelectThread(null);
            }}
          >
            <ArrowLeft size={14} aria-hidden="true" /> Chat
          </button>
          {openIds.map((id) => {
            const t = byId.get(id);
            const title = t?.title ?? "Thread";
            const look = t ? statusLook(t.status, t.unchecked, t.no_change, t.landed, t.needs_pull) : null;
            const active = id === selectedThreadId;
            return (
              <div key={id} className={active ? "thread-tab thread-tab-active" : "thread-tab"}>
                <button
                  type="button"
                  role="tab"
                  aria-selected={active}
                  className="thread-tab-label"
                  title={look ? `${title} · ${look.label}` : title}
                  onClick={() => onSelectThread(id)}
                >
                  {look ? <span className={`thread-tab-icon tone-${look.tone}`}>{look.icon}</span> : null}
                  <span>{title}</span>
                </button>
                <button
                  type="button"
                  className="thread-tab-close"
                  aria-label={`Close thread ${title}`}
                  onClick={() => closeTab(id)}
                >
                  <X size={12} />
                </button>
              </div>
            );
          })}
        </div>
        {threadView ?? <p className="thread-empty">Pick a thread tab, or open one from All threads.</p>}
      </div>
    );

  return (
    <OpenThreadSettings.Provider value={menuParts.settings ? openSettings : null}>
    <AgentPanel
      {...chat}
      timeline={timeline}
      className="super-panel super-slot"
      {...(supervising
        ? {
            starterPrompts: scratch ? SUPER_SCRATCH_STARTERS : SUPER_STARTERS,
            emptyIntro:
              "Give the Super-Agent a goal. It splits the work between agents that run side by side, each in its own copy. Each one is a thread you can open and steer.",
            composerPlaceholder: "Give the Super-Agent a goal, ask for a status, or steer a thread",
            onDryRun: undefined,
          }
        : {})}
      headerMiddle={headerMiddle}
      topSlot={topSlot}
      bodyOverride={swarmView}
      sidePanel={threadPanel}
      sideWidth={threadPaneWidth}
      onSideWidthChange={onThreadPaneWidthChange}
      renderToolCall={renderToolCall}
      timelineFooter={timelineFooter}
      onOpenThreadSettings={supervising && menuParts.settings ? () => openSettings() : undefined}
    />
    </OpenThreadSettings.Provider>
  );
}
