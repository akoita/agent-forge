import { memo, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode, type Ref } from "react";
import { createPortal } from "react-dom";
import { useFollowBottom } from "../hooks/useFollowBottom";
import { useHeaderSlot } from "../state/headerSlot";
import type { TimelineEntry } from "../hooks/useAcpSession";
import type {
  ACPConnectionState,
  AvailableCommand,
  PromptContext,
  DiffToolCallContent,
  HeldFilesAction,
  HeldFilesContent,
  ModelHealth,
  NetworkStatus,
  PermissionRequest,
  PlanEntry,
  RewindScope,
  SessionConfigOption,
  SessionInfo,
  SessionPresence,
  SessionRole,
  UsageReport,
} from "../types/acp";
import { WATCHING_NOTE } from "../types/acp";
import type { SandboxImageClient, TreeEntry } from "../types/workspace";
import { ApprovalDialog } from "./ApprovalDialog";
import { NetworkStatusLine } from "./NetworkStatusLine";
import { ProofTrail } from "./ProofTrail";
import { RunMeter, meterMatters } from "./RunMeter";
import { TurnReceiptCard } from "./TurnReceiptCard";
import { superTurnCost } from "../utils/receipt";
import { ForkMenu, RewindMenu } from "./RewindMenu";
import { ErrorCard } from "./ErrorCard";
import { ModelHealthNotice } from "./ModelHealthNotice";
import { ContextIcon, PromptComposer, type ComposerHandle, type MentionProvider } from "./PromptComposer";
import { SafeMarkdown } from "./SafeMarkdown";
import { ActivityGroup, ThoughtLine, type ActivityStep } from "./ActivityGroup";
import { AGENT_ROLES, TurnRoleChip } from "./TurnRole";
import { ToolCallCard, type ToolCallEntry } from "./ToolCallCard";
import { CopyButton } from "./CopyButton";
import { ResizeHandle } from "./ResizeHandle";
import { turnMarks } from "../utils/turns";
import { imageDataUrl, type PromptImage } from "../utils/promptImages";

export interface StarterPrompt {
  label: string;
  text: string;
}

/** One-click starting points for an empty conversation. */
const STARTER_PROMPTS: StarterPrompt[] = [
  { label: "Explain this repo", text: "Explain how this repository is organized and how to run it." },
  { label: "Run the tests", text: "Run the test suite and summarize any failures with their likely cause." },
  { label: "Start the dev server", text: "Start this project's dev server in the background and tell me its port." },
  { label: "Find a bug", text: "Look for a likely bug in this codebase, show me where, and propose a fix." },
];

/** The same, for a conversation without a project. */
export const SCRATCH_STARTERS: StarterPrompt[] = [
  { label: "Explain an idea", text: "Explain how public-key encryption works to someone new to it." },
  { label: "Write a small script", text: "Write a small script that renames photos by the date they were taken." },
  { label: "Plan something new", text: "Help me plan a new project. Ask me what you need to know first." },
  { label: "Compare two options", text: "Compare two ways to store an app's data, and tell me when to pick each." },
];
export const SCRATCH_INTRO =
  "Ask anything below. You don't need a project: files the agent makes stay in a private folder.";
/** What **Continue with more budget** sends after a turn stopped at a limit. */
export const CONTINUE_PROMPT = "Continue from where you stopped.";
export const SCRATCH_AGENT_HINT = "With you, in a private folder. You see each step and can undo the turn.";

type TimelineRow =
  | { kind: "entry"; entry: TimelineEntry }
  | { kind: "group"; id: string; steps: ActivityStep[]; live: boolean };

/**
 * Folds each run of two or more steps (tool calls and reasoning notes)
 * between messages into one group. The last run stays live while a turn runs.
 */
const ITERATION_MARKER = /^\s*Iteration \d+\/\d+\s*/;

export function groupTimeline(
  timeline: TimelineEntry[],
  promptRunning: boolean,
  /** Tool calls shown on their own row, never folded into a group. */
  isInline: (entry: ToolCallEntry) => boolean = () => false,
): TimelineRow[] {
  const rows: TimelineRow[] = [];
  let run: ActivityStep[] = [];
  const flush = (isLast: boolean): void => {
    const tools = run.filter((step) => step.kind === "tool").length;
    if (run.length >= 2 && tools >= 1) {
      rows.push({ kind: "group", id: `grp-${run[0].id}`, steps: run, live: isLast && promptRunning });
    } else {
      rows.push(...run.map((entry): TimelineRow => ({ kind: "entry", entry })));
    }
    run = [];
  };
  for (const entry of timeline) {
    if (entry.kind === "thought") {
      // The loop's "Iteration 3/25" ticks say nothing a step does not.
      const text = entry.text.replace(ITERATION_MARKER, "");
      if (text.trim()) {
        run.push(text === entry.text ? entry : { ...entry, text });
      }
    } else if (entry.kind === "tool" && !isInline(entry)) {
      run.push(entry);
    } else {
      flush(false);
      rows.push({ kind: "entry", entry });
    }
  }
  flush(true);
  return rows;
}

const AssistantMessage = memo(function AssistantMessage({
  text,
  label,
  onOpenFile,
}: {
  text: string;
  label: string;
  onOpenFile?: (path: string) => void;
}) {
  return (
    <div className="timeline-item timeline-msg timeline-assistant">
      <div className="timeline-role">
        <span className="timeline-role-name">{label}</span>
        <CopyButton text={text} label="Copy message" className="timeline-copy" />
      </div>
      <SafeMarkdown text={text} onOpenFile={onOpenFile} />
    </div>
  );
});

export interface AgentPanelProps {
  connected: boolean;
  connectionState: ACPConnectionState;
  sessions: SessionInfo[];
  activeSessionId: string | null;
  configOptions: SessionConfigOption[];
  availableCommands: AvailableCommand[];
  planEntries: PlanEntry[];
  timeline: TimelineEntry[];
  pendingPermission: PermissionRequest | null;
  /** Approvals waiting, the shown one included. */
  pendingPermissionCount?: number;
  /** Latest usage of the turn, when the agent reports it. */
  usage?: UsageReport | null;
  /** The sandbox network while it is open; null when off. */
  network?: NetworkStatus | null;
  onNetworkOff?: () => void;
  promptRunning: boolean;
  /** Other windows or people in this chat; null when there are none. */
  presence?: SessionPresence | null;
  /** This window is a viewer's: it cannot send messages. */
  watching?: boolean;
  onTakeOver?: () => void;
  agentError: string;
  /** True when the agent advertised ACP `promptCapabilities.image`. */
  imageInputSupported?: boolean;
  onDismissError: () => void;
  onSelectSession: (sessionId: string) => void;
  onNewSession: () => void;
  onChangeConfig: (configId: string, value: string) => void;
  onSendPrompt: (text: string, images: PromptImage[], context?: PromptContext[], role?: SessionRole) => void;
  onCancelTurn: () => void;
  onRespondPermission: (requestId: number, optionId: string, pattern?: string) => void;
  onOpenLocation: (path: string, line: number | null) => void;
  onReviewDiff?: (diff: DiffToolCallContent, entry: ToolCallEntry) => void;
  /** Workspace files offered by "@" in the prompt box. */
  files?: TreeEntry[];
  /** Symbols and live context for the @ picker. */
  mentions?: MentionProvider;
  /** Unsent drafts by session id, owned by the app so they outlive this panel. */
  draftStore?: Map<string, string>;
  composerRef?: Ref<ComposerHandle>;
  /** Set when the selected provider has no API key; the prompt box then offers "Add key". */
  missingKey?: { provider: string; label: string; envVar: string; note?: string } | null;
  onAddKey?: (provider: string) => void;
  /** Providers without an API key; the model picker marks their models. */
  keylessProviders?: ReadonlySet<string>;
  /** Builds a missing bundled sandbox image from an error card. */
  sandboxImages?: SandboxImageClient;
  /** Whether the session's model answered a minimal request. */
  modelHealth?: ModelHealth;
  onRecheckModel?: () => void;
  /** Run one turn on the keyless scripted model. */
  onDryRun?: () => void;
  /** Go back to before a turn (1-based); absent when the bridge has no checkpoints. */
  /** Keep or remove files held outside the project; resolves to an error, or "". */
  onReadHeldFiles?: (id: string) => Promise<HeldFilesContent>;
  onHeldFiles?: (id: string, action: HeldFilesAction) => Promise<string>;
  onRewindTurn?: (turn: number, scope: RewindScope) => void;
  /** Start a new session from a turn; absent when the bridge cannot fork. */
  onForkTurn?: (turn: number, code: boolean) => void;
  /** Who takes the next message; with `onTurnRoleChange`, the prompt box offers the switch. */
  turnRole?: SessionRole;
  onTurnRoleChange?: (role: SessionRole) => void;
  starterPrompts?: StarterPrompt[];
  /** First line of the empty conversation. */
  emptyIntro?: string;
  /** Shown under the starters, such as a way to open a project. */
  emptyFooter?: ReactNode;
  /** Offer the dry run under the starters; off where there is no file for it to read. */
  dryRunIntro?: boolean;
  /** What the Agent role does here, when it does not work in a project's folder. */
  agentHint?: string;
  /** Offers the settings of the Super-Agent's threads beside the prompt box's own. */
  onOpenThreadSettings?: () => void;
  /** Shown in the header after the session controls, such as a thread summary. */
  headerMiddle?: ReactNode;
  /** Controls at the end of the header, such as a settings button. */
  headerExtra?: ReactNode;
  /** Shown under the header, above the conversation. */
  topSlot?: ReactNode;
  /** Replaces the conversation and prompt box, for example to show one thread. */
  bodyOverride?: ReactNode;
  /** Shown beside the conversation, which keeps its prompt box, for example one thread. */
  sidePanel?: ReactNode;
  /** Width of the side panel, percent of the split; dragging the divider changes it. */
  sideWidth?: number;
  onSideWidthChange?: (width: number) => void;
  className?: string;
  composerPlaceholder?: string;
  /** Render a tool call as its own row, for example as a card; return null for the default. */
  renderToolCall?: (entry: ToolCallEntry) => ReactNode | null;
  /** Shown after the conversation, above the prompt box. */
  timelineFooter?: ReactNode;
  /** The editable plan document; replaces the read-only plan list when given (#346). */
  planSlot?: ReactNode;
}

/** Side panel width bounds, percent of the split. */
export const SIDE_WIDTH_MIN = 25;
export const SIDE_WIDTH_MAX = 75;
export const SIDE_WIDTH_DEFAULT = 50;

interface SplitBodyProps {
  side?: ReactNode;
  width?: number;
  onWidthChange?: (width: number) => void;
  children: ReactNode;
}

/** Below this width the chat and a thread cannot be read side by side. */
const SPLIT_MIN_PX = 600;

/**
 * The conversation, with an optional panel beside it and a draggable divider between.
 *
 * The conversation keeps the same elements with and without the panel: rebuilding
 * them would lose its scroll position and stop it following new output.
 */
function SplitBody({ side, width, onWidthChange, children }: SplitBodyProps) {
  const rowRef = useRef<HTMLDivElement>(null);
  // Without a saved width the divider still moves; the size lasts until the panel closes.
  const [localWidth, setLocalWidth] = useState(SIDE_WIDTH_DEFAULT);
  const [narrow, setNarrow] = useState(false);
  const split = Boolean(side);
  useEffect(() => {
    const row = rowRef.current;
    if (!split || !row || typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(() => setNarrow(row.clientWidth > 0 && row.clientWidth < SPLIT_MIN_PX));
    observer.observe(row);
    return () => observer.disconnect();
  }, [split]);
  const current = width ?? localWidth;
  const change = (next: number): void => {
    const rounded = Math.round(next);
    if (onWidthChange) onWidthChange(rounded);
    else setLocalWidth(rounded);
  };
  return (
    <div className={!side ? "agent-unsplit" : narrow ? "agent-split is-narrow" : "agent-split"} ref={rowRef}>
      <div className={side ? "agent-split-main" : "agent-unsplit"}>{children}</div>
      {side && (
        <>
          <ResizeHandle
            label="Resize thread panel"
            value={current}
            min={SIDE_WIDTH_MIN}
            max={SIDE_WIDTH_MAX}
            defaultValue={SIDE_WIDTH_DEFAULT}
            containerRef={rowRef}
            onChange={change}
          />
          <div className="agent-split-side" style={{ "--side-width": `${current}%` } as CSSProperties}>
            {side}
          </div>
        </>
      )}
    </div>
  );
}

export function AgentPanel({
  connected,
  connectionState,
  sessions,
  activeSessionId,
  configOptions,
  availableCommands,
  planEntries,
  timeline,
  pendingPermission,
  pendingPermissionCount = 1,
  usage = null,
  network = null,
  onNetworkOff,
  promptRunning,
  presence = null,
  watching = false,
  onTakeOver,
  agentError,
  imageInputSupported = false,
  onDismissError,
  onSelectSession,
  onNewSession,
  onChangeConfig,
  onSendPrompt,
  onCancelTurn,
  onRespondPermission,
  onOpenLocation,
  onReviewDiff,
  files = [],
  mentions,
  missingKey = null,
  onAddKey,
  keylessProviders,
  sandboxImages,
  draftStore,
  composerRef,
  modelHealth = { status: "unknown" },
  onRecheckModel = () => {},
  onDryRun,
  onRewindTurn,
  onReadHeldFiles,
  onHeldFiles,
  onForkTurn,
  turnRole = "agent",
  onTurnRoleChange,
  starterPrompts = STARTER_PROMPTS,
  emptyIntro = "What should the agent do? Type below, or start from one of these:",
  headerMiddle,
  headerExtra,
  topSlot,
  bodyOverride,
  sidePanel,
  sideWidth,
  onSideWidthChange,
  className,
  dryRunIntro = true,
  emptyFooter,
  agentHint,
  onOpenThreadSettings,
  composerPlaceholder,
  renderToolCall,
  timelineFooter,
  planSlot,
}: AgentPanelProps) {
  const localComposerRef = useRef<ComposerHandle>(null);
  const timelineRef = useRef<HTMLDivElement>(null);
  // The latest prompt you sent: sending one, or opening another session, jumps to the end.
  const lastPromptId = useMemo(() => {
    for (let i = timeline.length - 1; i >= 0; i -= 1) {
      if (timeline[i].kind === "user") return timeline[i].id;
    }
    return null;
  }, [timeline]);
  const onTimelineScroll = useFollowBottom(timelineRef, timeline, `${activeSessionId ?? ""}:${lastPromptId ?? ""}`);
  const waiting = pendingPermission !== null;
  const marks = useMemo(
    () => turnMarks(timeline, { running: promptRunning, waiting }),
    [timeline, promptRunning, waiting],
  );
  // One turn needs no map of the conversation.
  const trailShown = marks.length > 1;
  const [readingTurn, setReadingTurn] = useState<number | null>(null);
  // A jump near the end cannot bring its turn to the top: the turn picked still counts as the one read.
  const jumping = useRef(false);
  const updateReadingTurn = useCallback(() => {
    if (jumping.current) return;
    const box = timelineRef.current;
    if (!box) return;
    const heads = Array.from(box.querySelectorAll<HTMLElement>("[data-turn]"));
    const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 8;
    // The turn whose prompt last passed the top of the view.
    const line = box.getBoundingClientRect().top + 48;
    const read = atEnd ? heads.at(-1) : heads.filter((el) => el.getBoundingClientRect().top <= line).at(-1);
    setReadingTurn(Number((read ?? heads[0])?.dataset.turn) || null);
  }, []);
  useEffect(() => {
    if (trailShown) updateReadingTurn();
  }, [trailShown, marks.length, updateReadingTurn]);
  const jumpToTurn = useCallback((turn: number) => {
    const head = timelineRef.current?.querySelector<HTMLElement>(`[data-turn="${turn}"]`);
    jumping.current = true;
    head?.scrollIntoView?.({ block: "start" });
    setReadingTurn(turn);
    // The scroll event comes with the next frame.
    setTimeout(() => {
      jumping.current = false;
    }, 100);
  }, []);
  const composer = composerRef ?? localComposerRef;
  const composerEnabled = connected && Boolean(activeSessionId);
  const currentProvider = configOptions.find((opt) => opt.id === "provider")?.currentValue ?? "";
  // The "Add key" notice above the prompt box shows whenever the model has no key.
  const keyNoticeShown = Boolean(missingKey && onAddKey);
  // Turn number of each user message and receipt, for rewinding, and who took each entry's turn.
  const { turnOf, roleOf, firstHandover, lastHandover } = useMemo(() => {
    const turns = new Map<string, number>();
    const roles = new Map<string, SessionRole>();
    let turn = 0;
    let role: SessionRole = "agent";
    let first = 0;
    let last = 0;
    for (const entry of timeline) {
      if (entry.kind === "user") {
        turn += 1;
        role = entry.role ?? "agent";
        if (role === "supervisor") {
          first ||= turn;
          last = turn;
        }
      }
      if (entry.kind === "user" || entry.kind === "receipt") turns.set(entry.id, turn);
      roles.set(entry.id, role);
    }
    return { turnOf: turns, roleOf: roles, firstHandover: first, lastHandover: last };
  }, [timeline]);
  const history = useMemo(
    () =>
      timeline
        .filter((entry) => entry.kind === "user")
        .map((entry) => (entry.kind === "user" ? entry.text : ""))
        .filter((text) => text.trim().length > 0),
    [timeline],
  );

  const rows = useMemo(
    () =>
      groupTimeline(timeline, promptRunning, renderToolCall ? (entry) => renderToolCall(entry) !== null : undefined),
    [timeline, promptRunning, renderToolCall],
  );
  const openFile = useCallback((path: string) => onOpenLocation(path, null), [onOpenLocation]);
  const headerSlot = useHeaderSlot();

  function seedPrompt(text: string): void {
    const handle = typeof composer === "object" && composer !== null ? composer.current : null;
    handle?.setDraft(text);
  }

  const header = (
    <div className="agent-panel-header" role="group" aria-label="Chat controls">
      <div className="agent-session-bar">
        <label htmlFor="acp-session-select" className="sr-only">
          ACP Session
        </label>
        <select
          id="acp-session-select"
          className="agent-select"
          value={activeSessionId ?? ""}
          disabled={!connected || promptRunning}
          onChange={(ev) => onSelectSession(ev.target.value)}
        >
          {!activeSessionId ? <option value="">No active session</option> : null}
          {activeSessionId && !sessions.some((s) => s.sessionId === activeSessionId) ? (
            <option value={activeSessionId}>{activeSessionId}</option>
          ) : null}
          {sessions.map((sess) => (
            <option key={sess.sessionId} value={sess.sessionId}>
              {sess.title || sess.sessionId}
            </option>
          ))}
        </select>
        <button
          type="button"
          className="btn-secondary"
          disabled={!connected || promptRunning}
          title={promptRunning ? "Wait for the current reply to finish" : "New conversation. Threads keep running."}
          onClick={onNewSession}
        >
          New
        </button>
      </div>
      {headerMiddle}
      {/* The top bar's status pill says when a turn runs; this one is only about the connection. */}
      {connectionState === "connected" ? null : (
        <span className={`agent-conn-pill state-${connectionState}`}>{connectionState}</span>
      )}
      {presence ? (
        <span className="agent-presence" role="status" title={presence.who?.join(", ") || undefined}>
          {presence.others === 1 ? "1 other here" : `${presence.others} others here`}
          {" · "}
          {presence.driving ? "you drive" : presence.taken ? "someone else drives" : "nobody drives"}
          {presence.role === "viewer" ? " · you watch" : null}
          {presence.driving || !onTakeOver || presence.role === "viewer" ? null : (
            <button type="button" className="btn-secondary" onClick={onTakeOver}>
              Take over
            </button>
          )}
        </span>
      ) : null}
      {headerExtra}
    </div>
  );

  return (
    <aside
      className={className ? `studio-agent-slot ${className}` : "studio-agent-slot"}
      aria-label="Chat"
    >
      {headerSlot ? createPortal(header, headerSlot) : header}

      {topSlot}

      {bodyOverride ?? (
      <SplitBody side={sidePanel} width={sideWidth} onWidthChange={onSideWidthChange}>

      {agentError ? (
        <div className="agent-error-banner" role="alert">
          <span>{agentError}</span>
          <button type="button" className="btn-secondary" onClick={onDismissError}>
            Dismiss
          </button>
        </div>
      ) : null}


      {planSlot !== undefined ? (
        planSlot
      ) : planEntries.length > 0 ? (
        <div className="agent-plan-box" aria-label="Execution Plan">
          <div className="tool-section-label">Plan</div>
          <ul className="agent-plan-list">
            {planEntries.map((step, idx) => (
              <li key={`${step.content}-${idx}`} className={`plan-item plan-${step.status}`}>
                <span className="plan-status-tag">{step.status}</span>
                <span>{step.content}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <div className={`agent-conversation${trailShown ? " has-trail" : ""}`}>
        {trailShown ? <ProofTrail marks={marks} current={readingTurn} onJump={jumpToTurn} /> : null}
        <div
          className="agent-timeline"
          ref={timelineRef}
          onScroll={() => {
            onTimelineScroll();
            if (trailShown) updateReadingTurn();
          }}
        >
          {timeline.length === 0 ? (
            <div className="empty-hint">
              {composerEnabled ? (
                <div className="starter-prompts">
                  <ModelHealthNotice
                    health={
                      // The "Add key" notice above the prompt box already says this.
                      keyNoticeShown && modelHealth.status === "error" && modelHealth.error.code === "missing_key"
                        ? { status: "unknown" }
                        : modelHealth
                    }
                    onAddKey={onAddKey ? () => onAddKey(currentProvider) : undefined}
                    configOptions={configOptions}
                    onChangeConfig={onChangeConfig}
                    onRecheck={onRecheckModel}
                    onNewSession={onNewSession}
                    onDryRun={onDryRun}
                  />
                  <p>{emptyIntro}</p>
                  <div className="starter-grid">
                    {starterPrompts.map((starter) => (
                      <button
                        key={starter.label}
                        type="button"
                        className="starter-card"
                        onClick={() => seedPrompt(starter.text)}
                      >
                        <span className="starter-label">{starter.label}</span>
                        <span className="starter-text">{starter.text}</span>
                      </button>
                    ))}
                  </div>
                  {onTurnRoleChange && turnRole === "agent" ? (
                    <p className="starter-handover">
                      Several things at once?{" "}
                      <button type="button" className="link-button" onClick={() => onTurnRoleChange("supervisor")}>
                        Hand them to the Super-Agent
                      </button>
                      , and agents work on them side by side.
                    </p>
                  ) : null}
                  {emptyFooter}
                  {/* Without a key the dry run is the way to try Studio, so it stays offered (#711). */}
                  {onDryRun && dryRunIntro && (modelHealth.status !== "error" || keyNoticeShown) ? (
                    <p className="model-health-dry">
                      New here?{" "}
                      <button type="button" className="link-button" onClick={onDryRun}>
                        Try a dry run
                      </button>
                      : a scripted model lists this folder, reads a file and runs one command. No key,
                      no cost, nothing changed.
                    </p>
                  ) : null}
                </div>
              ) : connected ? (
                "Starting a session..."
              ) : (
                "Connect to the ACP bridge to start a coding session."
              )}
            </div>
          ) : (
            rows.map((row) => {
              if (row.kind === "group") {
                return (
                  <div key={row.id} className="timeline-item">
                    <ActivityGroup
                      steps={row.steps}
                      live={row.live}
                      onOpenLocation={onOpenLocation}
                      onReviewDiff={onReviewDiff}
                    />
                  </div>
                );
              }
              const entry = row.entry;
              if (entry.kind === "user") {
                return (
                  <div key={entry.id} className="timeline-item timeline-msg timeline-user" data-turn={turnOf.get(entry.id)}>
                    <div className="timeline-role">
                      <span className="timeline-role-name">You</span>
                      {firstHandover > 0 ? <TurnRoleChip role={entry.role ?? "agent"} /> : null}
                      {entry.text ? (
                        <CopyButton text={entry.text} label="Copy message" className="timeline-copy" />
                      ) : null}
                      {onRewindTurn && turnOf.get(entry.id) ? (
                        <RewindMenu
                          turn={turnOf.get(entry.id)!}
                          disabled={promptRunning}
                          keepsThreads={turnOf.get(entry.id)! <= lastHandover}
                          onRewind={onRewindTurn}
                        />
                      ) : null}
                      {onForkTurn && turnOf.get(entry.id) ? (
                        <ForkMenu turn={turnOf.get(entry.id)!} disabled={promptRunning} onFork={onForkTurn} />
                      ) : null}
                    </div>
                    {entry.images && entry.images.length > 0 ? (
                      <div className="timeline-images">
                        {entry.images.map((img, idx) => (
                          <img
                            key={`${entry.id}-img-${idx}`}
                            className="timeline-image"
                            src={imageDataUrl(img)}
                            alt={`Attached image ${idx + 1}`}
                          />
                        ))}
                      </div>
                    ) : null}
                    {entry.text ? <div className="timeline-plain">{entry.text}</div> : null}
                    {entry.context && entry.context.length > 0 ? (
                      <ul className="timeline-context" aria-label="Attached context">
                        {entry.context.map((ctx, idx) => (
                          <li key={`${entry.id}-ctx-${idx}`} className="context-chip is-static">
                            <ContextIcon kind={ctx.kind} />
                            <span className="context-chip-label">{ctx.label}</span>
                          </li>
                        ))}
                      </ul>
                    ) : null}
                  </div>
                );
              }
              if (entry.kind === "assistant") {
                return (
                  <AssistantMessage
                    key={entry.id}
                    text={entry.text}
                    label={AGENT_ROLES[roleOf.get(entry.id) ?? "agent"].label}
                    onOpenFile={openFile}
                  />
                );
              }
              if (entry.kind === "thought") {
                return (
                  <div key={entry.id} className="timeline-item">
                    <ThoughtLine text={entry.text} />
                  </div>
                );
              }
              if (entry.kind === "error") {
                return (
                  <div key={entry.id} className="timeline-item">
                    <ErrorCard
                      error={entry.error}
                      configOptions={configOptions}
                      onRetry={
                        entry.prompt && !promptRunning && composerEnabled
                          ? () => onSendPrompt(entry.prompt, [], undefined, roleOf.get(entry.id))
                          : undefined
                      }
                      onContinue={
                        !promptRunning && composerEnabled
                          ? () => onSendPrompt(CONTINUE_PROMPT, [], undefined, roleOf.get(entry.id))
                          : undefined
                      }
                      onNewSession={onNewSession}
                      onChangeConfig={onChangeConfig}
                      onAddKey={onAddKey ? () => onAddKey(currentProvider) : undefined}
                      sandboxImages={sandboxImages}
                    />
                  </div>
                );
              }
              if (entry.kind === "receipt") {
                if (roleOf.get(entry.id) === "supervisor") {
                  // Threads carry their own proof and cost; this is what the chat itself used.
                  return (
                    <p key={entry.id} className="timeline-item super-turn-cost" title="Without its threads, which show their own cost">
                      {superTurnCost(entry.receipt)}
                    </p>
                  );
                }
                return (
                  <div key={entry.id} className="timeline-item" data-receipt-turn={turnOf.get(entry.id)}>
                    <TurnReceiptCard
                      receipt={entry.receipt}
                      onOpenLocation={onOpenLocation}
                      canRewind={Boolean(onRewindTurn && turnOf.get(entry.id))}
                      onReadHeldFiles={onReadHeldFiles}
                      onHeldFiles={onHeldFiles}
                    />
                  </div>
                );
              }
              const custom = renderToolCall?.(entry);
              if (custom) {
                return (
                  <div key={entry.id} className="timeline-item">
                    {custom}
                  </div>
                );
              }
              return (
                <div key={entry.id} className="timeline-item">
                  <ToolCallCard entry={entry} onOpenLocation={onOpenLocation} onReviewDiff={onReviewDiff} />
                </div>
              );
            })
          )}
          {timelineFooter}
          {pendingPermission ? (
            <ApprovalDialog
              request={pendingPermission}
              queueLength={pendingPermissionCount}
              onRespond={onRespondPermission}
            />
          ) : null}
        </div>
      </div>

      {missingKey && onAddKey ? (
        <div className="composer-key-notice" role="status">
          <span>
            {missingKey.label} needs an API key before the agent can run.
            {missingKey.note ? ` ${missingKey.note}` : null}
          </span>
          <button type="button" className="btn-primary" onClick={() => onAddKey(missingKey.provider)}>
            Add key
          </button>
        </div>
      ) : null}

      {network ? <NetworkStatusLine network={network} onTurnOff={onNetworkOff} /> : null}

      <PromptComposer
        ref={composer}
        sessionId={activeSessionId}
        enabled={composerEnabled}
        promptRunning={promptRunning}
        availableCommands={availableCommands}
        configOptions={configOptions}
        modelHealth={modelHealth}
        keylessProviders={keylessProviders}
        imageInputSupported={imageInputSupported}
        files={files}
        mentions={mentions}
        history={history}
        draftStore={draftStore}
        onChangeConfig={onChangeConfig}
        onSend={onSendPrompt}
        onCancel={onCancelTurn}
        placeholder={watching || presence?.role === "viewer" ? WATCHING_NOTE : composerPlaceholder}
        agentHint={agentHint}
        onOpenThreadSettings={onOpenThreadSettings}
        turnRole={turnRole}
        onTurnRoleChange={onTurnRoleChange}
        footer={
          usage && meterMatters(usage, promptRunning) ? (
            <RunMeter
              report={usage}
              running={promptRunning}
              onSwitchModel={(model) => onChangeConfig("model", model)}
            />
          ) : undefined
        }
      />
      </SplitBody>
      )}
    </aside>
  );
}
