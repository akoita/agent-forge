import { NeedsYou } from "./NeedsYou";
import { ThreadHostRequestCard } from "./ThreadHostRequest";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  ArrowDownToLine,
  FileDown,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  CircleSlash,
  MessageSquareText,
  Clock,
  FileDiff,
  GitMerge,
  Wand2,
  Loader2,
  Play,
  RotateCcw,
  Settings2,
  ShieldAlert,
  ExternalLink,
  GitPullRequest,
  X,
  XCircle,
} from "lucide-react";
import { AgentPanel, type AgentPanelProps, type StarterPrompt } from "./AgentPanel";
import { CopyButton } from "./CopyButton";
import { PromptComposer } from "./PromptComposer";
import { contextAsText } from "../utils/mentions";
import type { ToolCallEntry } from "./ToolCallCard";
import type { TimelineEntry } from "../hooks/useAcpSession";
import { SafeMarkdown } from "./SafeMarkdown";
import { SwarmCard, SwarmView, SwarmsPanel, SwarmsToggle, swarmIdOf } from "./SwarmCard";
import type {
  InboxEntry,
  SuperSwarm,
  SwarmCandidate,
  SwarmDetailResponse,
  SuperThread,
  SuperThreadDetail,
  ThreadError,
  OnReady,
  ThreadNetwork,
  ThreadFolder,
  ThreadIntegration,
  ThreadSettings,
  ThreadStatus,
} from "../types/workspace";

/** Starting points for an empty Super-Agent conversation. */
const SUPER_STARTERS: StarterPrompt[] = [
  {
    label: "Split a feature into threads",
    text: "Add a /health endpoint with a test, and document it in the README. Use separate threads.",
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

type Tone = "neutral" | "info" | "warn" | "danger" | "success" | "muted";

interface StatusLook {
  label: string;
  tone: Tone;
  icon: ReactNode;
}

const ICON = 14;

/** Label, color and icon of a thread status, shared by rows, badges and counts. */
export function statusLook(
  status: ThreadStatus,
  unchecked = false,
  noChange = false,
  landed = "",
  needsPull = false,
): StatusLook {
  switch (status) {
    case "queued":
      return { label: "Queued", tone: "neutral", icon: <Clock size={ICON} /> };
    case "running":
      return { label: "Working", tone: "info", icon: <Loader2 size={ICON} className="super-spin" /> };
    case "checking":
      return {
        label: "Checking",
        tone: "info",
        icon: <Loader2 size={ICON} className="super-spin" />,
      };
    case "needs_you":
      return { label: "Needs you", tone: "warn", icon: <ShieldAlert size={ICON} /> };
    case "ready":
      return unchecked
        ? { label: "Committed, unchecked", tone: "warn", icon: <AlertTriangle size={ICON} /> }
        : { label: "Committed", tone: "success", icon: <CheckCircle2 size={ICON} /> };
    case "answered":
      return { label: "Answered", tone: "success", icon: <MessageSquareText size={ICON} /> };
    case "conflict":
      return { label: "Conflict", tone: "warn", icon: <GitMerge size={ICON} /> };
    case "merged":
      if (noChange) return { label: "Nothing to change", tone: "muted", icon: <CheckCircle2 size={ICON} /> };
      if (landed === "applied") return { label: "Applied, not committed", tone: "success", icon: <FileDown size={ICON} /> };
      if (needsPull) return { label: "Merged on GitHub", tone: "info", icon: <GitPullRequest size={ICON} /> };
      return { label: "Merged", tone: "success", icon: <GitMerge size={ICON} /> };
    case "failed":
      return { label: "Failed", tone: "danger", icon: <XCircle size={ICON} /> };
    case "cancelled":
      return { label: "Cancelled", tone: "muted", icon: <CircleSlash size={ICON} /> };
  }
}

const ACTIVE: ReadonlySet<ThreadStatus> = new Set(["queued", "running", "checking"]);

export function isActive(thread: Pick<SuperThread, "status" | "live">): boolean {
  return ACTIVE.has(thread.status) || thread.live;
}

/** "45s", "3m", "1h 5m": how long a thread has run, or ran. */
export function formatElapsed(startedAt: number | null, endedAt: number | null, now: number): string {
  if (!startedAt) return "";
  const seconds = Math.max(0, Math.round((endedAt ?? now) - startedAt));
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (!active) return undefined;
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => window.clearInterval(timer);
  }, [active]);
  return now;
}

/** Order of the counts in the threads bar: what needs the user first. */
const COUNT_ORDER: ThreadStatus[] = [
  "needs_you",
  "running",
  "checking",
  "queued",
  "ready",
  "answered",
  "conflict",
  "failed",
];

interface ThreadCountsProps {
  counts: Partial<Record<ThreadStatus, number>>;
  /** Committed threads no check ran on: counted apart, never as plain "committed". */
  unchecked?: number;
}

function ThreadCounts({ counts, unchecked = 0 }: ThreadCountsProps) {
  const shown = (status: ThreadStatus) => (counts[status] ?? 0) - (status === "ready" ? unchecked : 0);
  const parts = COUNT_ORDER.filter((status) => shown(status) > 0);
  if (parts.length === 0 && unchecked === 0) return null;
  const uncheckedLook = statusLook("ready", true);
  return (
    <span className="thread-counts">
      {parts.map((status) => {
        const look = statusLook(status);
        return (
          <span
            key={status}
            className={`thread-count tone-${look.tone}`}
            title={`${shown(status)} ${look.label.toLowerCase()}`}
          >
            {look.icon}
            {shown(status)}
            <span className="thread-count-label"> {look.label.toLowerCase()}</span>
          </span>
        );
      })}
      {unchecked > 0 ? (
        <span className={`thread-count tone-${uncheckedLook.tone}`} title={`${unchecked} unchecked`}>
          {uncheckedLook.icon}
          {unchecked}
          <span className="thread-count-label"> unchecked</span>
        </span>
      ) : null}
    </span>
  );
}

interface ThreadsToggleProps {
  total: number;
  counts: Partial<Record<ThreadStatus, number>>;
  /** Committed threads that no check ran on. */
  unchecked?: number;
  open: boolean;
  onToggle: () => void;
}

/**
 * The thread summary that sits in the Super-Agent header: a count and live
 * status chips. It opens the full list under the header, so the panel keeps
 * one bar instead of two.
 */
export function ThreadsToggle({ total, counts, unchecked = 0, open, onToggle }: ThreadsToggleProps) {
  return (
    <button
      type="button"
      className="thread-list-head"
      aria-expanded={open}
      aria-controls="super-thread-list"
      title={open ? "Hide the thread list" : "Show every thread with its status"}
      onClick={onToggle}
    >
      {open ? <ChevronDown size={ICON} /> : <ChevronRight size={ICON} />}
      <span className="thread-list-title">All threads</span>
      <span className="thread-list-total">{total}</span>
      <ThreadCounts counts={counts} unchecked={unchecked} />
    </button>
  );
}

interface ThreadListProps {
  threads: SuperThread[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}

/** Every thread with its live status; opened from the header's thread summary. */
export function ThreadList({ threads, selectedId, onSelect }: ThreadListProps) {
  const now = useNow(threads.some(isActive));
  return (
    <section className="thread-list" id="super-thread-list" aria-label="Threads">
      {threads.length === 0 ? (
        <p className="thread-empty">
          No threads yet. Ask for a change below and the Super-Agent starts threads here. Each one
          works in its own copy of the repo until you merge it.
        </p>
      ) : (
        <ul className="thread-rows">
          {threads.map((thread) => {
            const look = statusLook(thread.status, thread.unchecked, thread.no_change, thread.landed, thread.needs_pull);
            const secondary =
              thread.status === "running" && thread.current_step
                ? thread.current_step
                : thread.detail;
            return (
              <li key={thread.id}>
                <button
                  type="button"
                  className={`thread-row tone-${look.tone}${thread.id === selectedId ? " is-selected" : ""}`}
                  onClick={() => onSelect(thread.id)}
                  aria-label={`Open thread ${thread.title}`}
                >
                  <span className="thread-row-icon">{look.icon}</span>
                  <span className="thread-row-main">
                    <span className="thread-row-title">{thread.title}</span>
                    {secondary ? <span className="thread-row-sub">{secondary}</span> : null}
                  </span>
                  <span className="thread-row-status">{look.label}</span>
                  <span className="thread-row-time">
                    {formatElapsed(thread.started_at, thread.finished_at, now)}
                  </span>
                  <ChevronRight size={ICON} className="thread-row-chevron" />
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}


/** Statuses that wait on the user, in the order the update card lists them. */
const NEEDS_USER: ReadonlySet<ThreadStatus> = new Set(["needs_you", "conflict", "ready", "answered", "failed"]);

/** The thread id a supervisor tool call is about: from its output, else its input. */
export function threadIdOf(entry: ToolCallEntry): string {
  const texts: string[] = [];
  if (typeof entry.rawOutput === "string") texts.push(entry.rawOutput);
  for (const block of entry.content) {
    if (block.type === "content" && block.content.type === "text") texts.push(block.content.text);
  }
  for (const text of texts) {
    const match = /`(tkt-[0-9a-f]+)`/.exec(text);
    if (match) return match[1];
  }
  const input = entry.rawInput as { thread_id?: unknown } | undefined;
  return typeof input?.thread_id === "string" ? input.thread_id : "";
}

interface ThreadActionsProps {
  thread: SuperThread;
  busy: boolean;
  integration?: ThreadIntegration;
  onOpen: () => void;
  onReviewDiff?: () => void;
  onIntegrate?: () => void;
  onOpenPullRequest?: () => void;
  /** Apply the change to your files as uncommitted edits. */
  onApply?: () => void;
  /** Fast-forward your branch after its pull request merged on GitHub. */
  onPull?: () => void;
  /** Whether the folder is a git repo with a GitHub remote. */
  folder?: ThreadFolder | null;
  /** After Apply clashed: the thread merges your files in and resolves the clash. */
  onResolve?: () => void;
  /** After Apply clashed: write the change with conflict markers for you to fix. */
  onApplyMarked?: () => void;
}

/** A thread whose work is committed on its branch and not merged yet. */
function isCommitted(thread: Pick<SuperThread, "status" | "live">): boolean {
  return (thread.status === "ready" || thread.status === "conflict") && !thread.live;
}

/**
 * The ways a committed thread lands. With a GitHub remote, a pull request comes
 * first: review on GitHub, merge there, then Pull. Without one, or in a folder
 * that is not a git repo, Apply brings the change in as uncommitted edits,
 * merged with yours. Merge stays available for a local git merge; it waits,
 * with the reason, while your own uncommitted changes would block it.
 */
function LandActions({
  thread,
  busy,
  folder,
  onIntegrate,
  onOpenPullRequest,
  onApply,
  onPull,
}: {
  thread: SuperThread;
  busy: boolean;
  folder?: ThreadFolder | null;
  onIntegrate?: () => void;
  onOpenPullRequest?: () => void;
  onApply?: () => void;
  onPull?: () => void;
}) {
  if (thread.needs_pull && onPull) {
    return (
      <button
        type="button"
        className="super-btn super-btn-primary"
        disabled={busy}
        title="Fast-forward your branch from origin. Your uncommitted changes are never overwritten."
        onClick={onPull}
      >
        <ArrowDownToLine size={ICON} /> Pull
      </button>
    );
  }
  if (!isCommitted(thread)) return null;
  const git = folder?.git !== false;
  const github = folder ? folder.remote === "github" : true;
  const blocked = thread.merge_blocked ?? "";
  const pr = thread.pr_url ? (
    <a className="super-btn super-btn-primary" href={thread.pr_url} target="_blank" rel="noreferrer">
      <GitPullRequest size={ICON} /> View pull request <ExternalLink size={12} />
    </a>
  ) : onOpenPullRequest && git && github ? (
    <button
      type="button"
      className="super-btn super-btn-primary"
      disabled={busy}
      title="Push this branch and open a pull request. Review and merge it on GitHub, then Pull."
      onClick={onOpenPullRequest}
    >
      <GitPullRequest size={ICON} /> Open PR
    </button>
  ) : null;
  const applyButton = onApply ? (
    <button
      type="button"
      className={pr ? "super-btn" : "super-btn super-btn-primary"}
      disabled={busy}
      title="Add this change to your files as uncommitted edits, merged with your own. Nothing is committed."
      onClick={onApply}
    >
      <FileDown size={ICON} /> Apply to my files
    </button>
  ) : null;
  const merge =
    onIntegrate && git && !thread.pr_url ? (
      <button
        type="button"
        className="super-btn"
        disabled={busy || Boolean(blocked)}
        title={blocked || "Merge this branch into your current branch with git"}
        onClick={onIntegrate}
      >
        <GitMerge size={ICON} /> Merge
      </button>
    ) : null;
  return (
    <>
      {pr}
      {applyButton}
      {merge}
    </>
  );
}

/** Where the work is, and why Merge waits, when it does. */
function CommittedNote({ thread }: { thread: SuperThread }) {
  if (!isCommitted(thread) || !thread.branch) return null;
  return (
    <p className="thread-committed">
      Committed on <code>{thread.branch}</code>
      {thread.pr_url ? ". A pull request is open for it." : null}
      {!thread.pr_url && thread.merge_blocked ? (
        <span className="thread-committed-why">
          Merge waits: {thread.merge_blocked} Apply to my files works anyway.
        </span>
      ) : null}
    </p>
  );
}

/** What the worker reported with report_problem, such as a check it could not run (#733). */
/** A problem report's first sentence, cut to one line; the card shows the rest on demand. */
export function problemSummary(detail: string, max = 160): string {
  const text = detail.trim();
  const end = text.search(/[.!?](\s|$)/);
  const first = end >= 0 ? text.slice(0, end + 1) : text;
  if (first.length <= max) return first;
  const cut = first.slice(0, max);
  const space = cut.lastIndexOf(" ");
  return `${(space > max / 2 ? cut.slice(0, space) : cut).trimEnd()}…`;
}

function ProblemNote({ thread }: { thread: SuperThread }) {
  const problems = thread.problems ?? [];
  if (problems.length === 0 || isActive(thread)) return null;
  return (
    <div className="thread-problem" role="note" aria-label="Problems the worker reported">
      <AlertTriangle size={ICON} />
      <div>
        <span className="thread-problem-title">The worker reported a problem</span>
        {problems.map((problem, idx) => {
          const short = problemSummary(problem.detail);
          return short === problem.detail ? (
            <span key={idx} className="thread-problem-detail">
              {problem.detail}
            </span>
          ) : (
            <details key={idx} className="thread-problem-more">
              <summary className="thread-problem-detail">{short}</summary>
              <span className="thread-problem-detail">{problem.detail}</span>
            </details>
          );
        })}
      </div>
    </div>
  );
}

/** Why the last Merge, Open PR or Apply did not go through, and a way past a clash. */
function IntegrationNote({
  integration,
  busy = false,
  onResolve,
  onApplyMarked,
}: {
  integration: ThreadIntegration;
  busy?: boolean;
  onResolve?: () => void;
  onApplyMarked?: () => void;
}) {
  const clash = integration.status === "conflict";
  return (
    <div className="thread-integration is-blocked" role="status">
      <AlertTriangle size={ICON} aria-hidden="true" />
      <div className="thread-integration-body">
        <p>
          <strong>
            {integration.status === "dirty"
              ? "Not merged. "
              : clash
                ? "Not applied. "
                : "Did not go through. "}
          </strong>
          {integration.detail}
        </p>
        {clash && (onResolve || onApplyMarked) ? (
          <div className="thread-integration-actions">
            {onResolve ? (
              <button
                type="button"
                className="super-btn super-btn-primary"
                disabled={busy}
                title="The thread merges your current files into its work and resolves the clash. Your files are not touched until you apply."
                onClick={onResolve}
              >
                <Wand2 size={ICON} /> Resolve with the thread
              </button>
            ) : null}
            {onApplyMarked ? (
              <button
                type="button"
                className="super-btn"
                disabled={busy}
                title="Write the change into your files with conflict markers where lines clash, for you to fix."
                onClick={onApplyMarked}
              >
                Apply with conflict markers
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
}

/** A model the recovery card can switch to. */
export interface ThreadModelChoice {
  value: string;
  label: string;
}

/**
 * Why a thread failed, in plain words, with a way out: pick another model and
 * run it again. A quota or key error does not go away by retrying the same model.
 */
export function ThreadErrorCard({
  error,
  busy,
  models = [],
  currentModel = "",
  onRetry,
}: {
  error: ThreadError;
  busy: boolean;
  models?: ThreadModelChoice[];
  currentModel?: string;
  onRetry?: (model?: string, fresh?: boolean) => void;
}) {
  const [choice, setChoice] = useState(currentModel);
  const canContinue = error.actions.some((a) => a.id === "continue");
  useEffect(() => setChoice(currentModel), [currentModel]);
  const canSwitch = error.actions.some((a) => a.id === "switch_model" || a.id === "switch_provider");
  const switching = Boolean(choice) && choice !== currentModel;
  return (
    <div className="thread-error" role="alert">
      <XCircle size={ICON} aria-hidden="true" />
      <div>
        <p className="thread-error-title">{error.title}</p>
        {error.cause ? <p>{error.cause}</p> : null}
        {error.code === "unknown" && error.detail ? <p className="thread-error-detail">{error.detail}</p> : null}
        {onRetry && canContinue ? (
          <div className="thread-error-actions">
            <button
              type="button"
              className="super-btn super-btn-primary"
              disabled={busy}
              onClick={() => onRetry(undefined, false)}
            >
              <Play size={ICON} /> Continue with more budget
            </button>
            <button type="button" className="super-btn" disabled={busy} onClick={() => onRetry(undefined, true)}>
              <RotateCcw size={ICON} /> Start over
            </button>
          </div>
        ) : onRetry ? (
          <div className="thread-error-actions">
            {canSwitch && models.length > 0 ? (
              <label>
                <span>Model</span>
                <select
                  aria-label="Model for the retry"
                  value={choice}
                  disabled={busy}
                  onChange={(ev) => setChoice(ev.target.value)}
                >
                  {models.map((m) => (
                    <option key={m.value} value={m.value}>
                      {m.label}
                    </option>
                  ))}
                </select>
              </label>
            ) : null}
            <button
              type="button"
              className="super-btn super-btn-primary"
              disabled={busy}
              onClick={() => onRetry(switching ? choice : undefined)}
            >
              <RotateCcw size={ICON} /> {switching ? "Switch model and retry" : "Retry"}
            </button>
          </div>
        ) : null}
      </div>
    </div>
  );
}

/** The card's second line: the live step, why it waits, or how it ended. */
export function cardSubtitle(
  thread: Pick<SuperThread, "status" | "live" | "current_step" | "detail" | "error">,
): string {
  // A running worker that waits for the user, such as a host request, says what it asks.
  if (thread.status === "needs_you" && thread.detail) return thread.detail;
  if (!isActive(thread)) return thread.error?.title || thread.detail;
  if (thread.current_step) return thread.current_step;
  return thread.status === "queued" ? thread.detail || "Queued" : "Starting";
}

/** One thread as a card in the chat: title, live status, and what to do next. */
export function ThreadCard({
  thread,
  busy,
  integration,
  onOpen,
  onReviewDiff,
  onIntegrate,
  onOpenPullRequest,
  onApply,
  onPull,
  folder,
  onResolve,
  onApplyMarked,
}: ThreadActionsProps) {
  const look = statusLook(thread.status, thread.unchecked, thread.no_change, thread.landed, thread.needs_pull);
  const now = useNow(isActive(thread));
  const sub = cardSubtitle(thread);
  const hasDiff = thread.has_diff ?? Boolean(thread.branch);
  return (
    <div className={`thread-card tone-${look.tone}`} aria-label={`Thread card ${thread.title}`}>
      <div className="thread-card-main">
        <span className="thread-row-icon">{look.icon}</span>
        <div className="thread-card-text">
          <span className="thread-card-title">{thread.title}</span>
          {sub ? <span className="thread-card-sub">{sub}</span> : null}
        </div>
        <span className="thread-card-status">
          <span className="thread-card-badge">{look.label}</span>
          {thread.started_at ? (
            <span className="thread-row-time">{formatElapsed(thread.started_at, thread.finished_at, now)}</span>
          ) : null}
        </span>
      </div>
      <div className="thread-card-actions">
        <button type="button" className="super-btn super-btn-quiet" onClick={onOpen}>
          Open <ChevronRight size={ICON} />
        </button>
        {hasDiff && !isActive(thread) && onReviewDiff ? (
          <button type="button" className="super-btn" disabled={busy} onClick={onReviewDiff}>
            <FileDiff size={ICON} /> Review diff
          </button>
        ) : null}
        <LandActions
          thread={thread}
          busy={busy}
          folder={folder}
          onIntegrate={onIntegrate}
          onOpenPullRequest={onOpenPullRequest}
          onApply={onApply}
          onPull={onPull}
        />
      </div>
      <CommittedNote thread={thread} />
      <ProblemNote thread={thread} />
      {integration ? (
        <IntegrationNote
          integration={integration}
          busy={busy}
          onResolve={onResolve}
          onApplyMarked={onApplyMarked}
        />
      ) : null}
    </div>
  );
}

/**
 * Moves each card-shaped tool call (a started thread or swarm) below the last
 * assistant message of its turn, so the reply that explains the cards comes
 * first. A card with no later message in its turn stays where it is.
 */
export function cardsAfterReply(
  timeline: TimelineEntry[],
  isCard: (entry: ToolCallEntry) => boolean,
): TimelineEntry[] {
  const out: TimelineEntry[] = [];
  let turn: TimelineEntry[] = [];
  const flush = () => {
    const lastReply = turn.reduce((last, entry, idx) => (entry.kind === "assistant" ? idx : last), -1);
    const moved = turn.filter((entry, idx) => idx < lastReply && entry.kind === "tool" && isCard(entry));
    if (moved.length === 0) {
      out.push(...turn);
    } else {
      const kept = turn.filter((entry) => !moved.includes(entry));
      const at = kept.lastIndexOf(turn[lastReply]) + 1;
      out.push(...kept.slice(0, at), ...moved, ...kept.slice(at));
    }
    turn = [];
  };
  for (const entry of timeline) {
    if (entry.kind === "user") flush();
    turn.push(entry);
  }
  flush();
  return out.length === timeline.length && out.every((entry, idx) => entry === timeline[idx]) ? timeline : out;
}

/** A thread that merged while Studio ran; the update reports it once it lands. */
function justMerged(thread: SuperThread): boolean {
  return thread.status === "merged" && thread.finished_at !== null;
}

/** "Threads finished. 2 merged into your branch. Waiting for you: 1 needs you." */
export function updateSentence(threads: SuperThread[]): string {
  const working = threads.filter(isActive).length;
  if (working > 0) {
    // Queued threads wait for budget or a worker slot: they are not working yet.
    const queued = threads.filter((t) => t.status === "queued" && !t.current_step).length;
    const busy = working - queued;
    if (busy === 0) return `${queued} ${queued === 1 ? "thread is" : "threads are"} queued.`;
    const waitingToo = queued ? `, ${queued} queued` : "";
    return `${busy} ${busy === 1 ? "thread is" : "threads are"} working${waitingToo}.`;
  }
  const count = (status: ThreadStatus) => threads.filter((t) => t.status === status).length;
  const toPull = threads.filter((t) => t.needs_pull).length;
  const uncheckedReady = threads.filter((t) => t.status === "ready" && t.unchecked).length;
  const checkedReady = count("ready") - uncheckedReady;
  const parts = [
    checkedReady ? `${checkedReady} committed, to open a PR, merge or apply` : "",
    uncheckedReady ? `${uncheckedReady} committed but unchecked, to review before you merge` : "",
    count("answered") ? `${count("answered")} answered, to read` : "",
    toPull ? `${toPull} merged on GitHub, to pull` : "",
    count("needs_you") ? `${count("needs_you")} ${count("needs_you") === 1 ? "needs" : "need"} you` : "",
    count("conflict") ? `${count("conflict")} with a merge conflict` : "",
    count("failed") ? `${count("failed")} failed` : "",
  ].filter(Boolean);
  const merged = threads.filter((t) => t.status === "merged" && !t.needs_pull && t.landed !== "applied").length;
  const applied = threads.filter((t) => t.status === "merged" && t.landed === "applied").length;
  const done =
    (merged ? ` ${merged} merged into your branch.` : "") +
    (applied ? ` ${applied} applied to your files, not committed.` : "");
  const waiting = parts.length ? ` Waiting for you: ${parts.join(", ")}.` : "";
  const reported = threads.filter((t) => (t.problems ?? []).length > 0).length;
  const problems = reported
    ? ` ${reported === 1 ? "1 worker" : `${reported} workers`} reported a problem: see ${reported === 1 ? "its card" : "their cards"}.`
    : "";
  return `Threads finished.${done}${waiting}${problems}`;
}

interface ThreadUpdateProps {
  threads: SuperThread[];
  /** Threads the chat already shows as cards; the update names them without repeating the card. */
  shownInline?: ReadonlySet<string>;
  busy: boolean;
  integrations: Record<string, ThreadIntegration>;
  actions: (thread: SuperThread) => Omit<ThreadActionsProps, "thread" | "busy" | "integration">;
  /**
   * The chat this update belongs to. Waiting threads another chat started stay
   * folded under one line instead of reading as this chat's problems (#741).
   * Leave it out to show every thread.
   */
  chatId?: string | null;
}

/** Whether a finished thread waiting for the user belongs to the chat with *chatId*. */
function inChat(thread: SuperThread, chatId: string | null | undefined, shownInline?: ReadonlySet<string>): boolean {
  if (chatId === undefined) return true;
  return Boolean(shownInline?.has(thread.id)) || (Boolean(thread.chat_id) && thread.chat_id === chatId);
}

/**
 * The Super-Agent's own report at the end of the chat: what is still working,
 * then what finished and waits for the user. It updates live, without a turn.
 */
export function ThreadUpdate({ threads, shownInline, busy, integrations, actions, chatId }: ThreadUpdateProps) {
  const [showEarlier, setShowEarlier] = useState(false);
  const working = threads.filter(isActive);
  const allWaiting = threads.filter(
    (t) => !isActive(t) && (NEEDS_USER.has(t.status) || justMerged(t) || Boolean(t.needs_pull)),
  );
  const waiting = allWaiting.filter((t) => inChat(t, chatId, shownInline));
  const earlier = allWaiting.filter((t) => !inChat(t, chatId, shownInline));
  const shown = working.length > 0 ? [...working, ...waiting] : waiting;
  if (shown.length === 0 && earlier.length === 0) return null;
  const cards = shown.filter((t) => !shownInline?.has(t.id));
  const earlierNote =
    earlier.length === 0 ? null : (
      <div className="thread-update-earlier">
        <span>
          {earlier.length === 1
            ? "1 thread from an earlier chat still waits for you."
            : `${earlier.length} threads from earlier chats still wait for you.`}{" "}
          They stay in All threads.
        </span>
        <button type="button" className="link-button" onClick={() => setShowEarlier((v) => !v)}>
          {showEarlier ? "Hide them" : "Show them"}
        </button>
      </div>
    );
  if (shown.length === 0) {
    return (
      <section className="thread-update" aria-label="Thread update">
        {earlierNote}
        {showEarlier ? (
          <EarlierCards threads={earlier} busy={busy} integrations={integrations} actions={actions} />
        ) : null}
      </section>
    );
  }
  return (
    <section className="thread-update" aria-label="Thread update">
      <div className="timeline-role">
        Super-Agent <span className="thread-update-live">{working.length > 0 ? "live" : "update"}</span>
      </div>
      <p className="thread-update-text">{updateSentence(shown)}</p>
      {cards.length === 0 ? null : (
      <div className="thread-update-cards">
        {cards.map((thread) => (
          <ThreadCard
            key={thread.id}
            thread={thread}
            busy={busy}
            integration={integrations[thread.id]}
            {...actions(thread)}
          />
        ))}
      </div>
      )}
      {earlierNote}
      {showEarlier ? (
        <EarlierCards threads={earlier} busy={busy} integrations={integrations} actions={actions} />
      ) : null}
    </section>
  );
}

/** The folded cards of threads that earlier chats started, marked as such. */
function EarlierCards({
  threads,
  busy,
  integrations,
  actions,
}: Pick<ThreadUpdateProps, "threads" | "busy" | "integrations" | "actions">) {
  return (
    <div className="thread-update-cards thread-update-cards-earlier" aria-label="From earlier chats">
      {threads.map((thread) => (
        <ThreadCard
          key={thread.id}
          thread={thread}
          busy={busy}
          integration={integrations[thread.id]}
          {...actions(thread)}
        />
      ))}
    </div>
  );
}

interface ThreadViewProps {
  thread: SuperThreadDetail | null;
  /** Summary from the list, shown while the detail loads. */
  summary: SuperThread | null;
  busy: boolean;
  integration?: ThreadIntegration;
  onBack: () => void;
  onMessage: (text: string) => Promise<void> | void;
  onApprove?: () => void;
  /** Answer the running worker's request to reach named hosts. */
  onAnswerHostRequest?: (allow: boolean, requestId: string) => void;
  onCancel?: () => void;
  onIntegrate?: () => void;
  onOpenPullRequest?: () => void;
  onApply?: () => void;
  onPull?: () => void;
  folder?: ThreadFolder | null;
  onResolve?: () => void;
  onApplyMarked?: () => void;
  onReviewDiff?: () => void;
  /** Run a failed or stopped thread again, optionally on another model or from scratch. */
  onRetry?: (model?: string, fresh?: boolean) => void;
  /** Models the recovery card offers, and the one picked now. */
  models?: ThreadModelChoice[];
  currentModel?: string;
  /** The same prompt box as the Agent's: model chip, @ context and drafts. */
  composer?: ThreadComposerProps;
}

/** What a thread's prompt box shares with the Super-Agent's. */
export type ThreadComposerProps = Pick<
  AgentPanelProps,
  "configOptions" | "onChangeConfig" | "modelHealth" | "files" | "mentions" | "draftStore"
>;

/** The setting a thread's run takes from the prompt box; the rest are chat-only. */
const THREAD_CHIPS = new Set(["model"]);

/** What each thread kind may do, shown on hover so a read-only thread's limits are clear. */
const KIND_HINTS: Record<string, string> = {
  research: "Reads files only: it cannot run commands. Ask for an investigate thread to run them.",
  review: "Reads files only: it cannot run commands. Ask for an investigate thread to run them.",
  investigate: "Runs commands in a throwaway copy. Its changes are discarded.",
};

const READ_ONLY_KINDS = new Set(["research", "review"]);

function messageHint(status: ThreadStatus): string {
  switch (status) {
    case "running":
    case "checking":
      return "It gets your message when its current attempt ends.";
    case "queued":
      return "It starts with your message added.";
    case "needs_you":
      return "Sending approves this thread and runs it again with your message.";
    case "ready":
    case "answered":
    case "conflict":
    case "merged":
      return "It runs again in this thread, from your current files, with your message.";
    default:
      return "It continues in a new thread with your message.";
  }
}

/** One thread, opened: live steps, the worker's report, its goal, and a way to step in. */
export function ThreadView({
  thread,
  summary,
  busy,
  integration,
  onBack,
  onMessage,
  onApprove,
  onAnswerHostRequest,
  onCancel,
  onIntegrate,
  onOpenPullRequest,
  onApply,
  onPull,
  folder,
  onResolve,
  onApplyMarked,
  onReviewDiff,
  onRetry,
  models,
  currentModel,
  composer,
}: ThreadViewProps) {
  const base = thread ?? summary;
  // The list refreshes live, so it shows a new network request before the detail does.
  const hostRequest = (summary ? summary.host_request : thread?.host_request) ?? null;
  const stepsRef = useRef<HTMLOListElement>(null);
  const now = useNow(Boolean(base && isActive(base)));
  const activity = thread?.activity ?? [];
  useEffect(() => {
    const list = stepsRef.current;
    if (list) list.scrollTop = list.scrollHeight;
  }, [activity.length]);
  const report = useMemo(() => {
    const replies = (thread?.conversation ?? []).filter((row) => row.role === "assistant");
    return replies.length > 0 ? replies[replies.length - 1].text : "";
  }, [thread?.conversation]);

  if (!base) {
    return (
      <div className="thread-view">
        <div className="thread-view-head">
          <button type="button" className="super-btn super-btn-quiet" onClick={onBack}>
            <X size={ICON} /> Close
          </button>
        </div>
        <p className="thread-empty">This thread is no longer listed.</p>
      </div>
    );
  }
  const look = statusLook(base.status, base.unchecked, base.no_change, base.landed, base.needs_pull);
  const live = isActive(base);
  const canCancel = !["merged", "failed", "cancelled"].includes(base.status);

  const chips = (composer?.configOptions ?? []).filter((opt) => THREAD_CHIPS.has(opt.id));

  return (
    <div className="thread-view" aria-label={`Thread ${base.title}`}>
      <div className="thread-view-head">
        <button type="button" className="super-btn super-btn-quiet" onClick={onBack}>
          <X size={ICON} /> Close
        </button>
        <div className="thread-view-title">
          <h2>{base.title}</h2>
          <div className="thread-view-meta">
            <span className={`thread-badge tone-${look.tone}`}>
              {look.icon}
              {look.label}
            </span>
            <span title={KIND_HINTS[base.kind]}>
              {READ_ONLY_KINDS.has(base.kind) ? `${base.kind}, read-only` : base.kind}
            </span>
            {base.attempts > 0 ? <span>attempt {base.attempts}</span> : null}
            {base.started_at ? (
              <span>{formatElapsed(base.started_at, base.finished_at, now)}</span>
            ) : null}
          </div>
        </div>
      </div>

      <div className="thread-actions">
        {base.status === "needs_you" && !hostRequest && onApprove ? (
          <button type="button" className="super-btn super-btn-primary" disabled={busy} onClick={onApprove}>
            <Play size={ICON} /> Let it run
          </button>
        ) : null}
        {(base.has_diff ?? Boolean(base.branch)) && onReviewDiff ? (
          <button type="button" className="super-btn" disabled={busy} onClick={onReviewDiff}>
            <FileDiff size={ICON} /> Review diff
          </button>
        ) : null}
        <LandActions
          thread={base}
          busy={busy}
          folder={folder}
          onIntegrate={onIntegrate}
          onOpenPullRequest={onOpenPullRequest}
          onApply={onApply}
          onPull={onPull}
        />
        {(base.status === "cancelled" || (base.status === "failed" && !base.error)) && onRetry ? (
          <button type="button" className="super-btn" disabled={busy} onClick={() => onRetry()}>
            <RotateCcw size={ICON} /> Run again
          </button>
        ) : null}
        {canCancel && onCancel ? (
          <button type="button" className="super-btn super-btn-danger" disabled={busy} onClick={onCancel}>
            <X size={ICON} /> {live ? "Stop" : "Cancel"}
          </button>
        ) : null}
      </div>

      <div className="thread-view-body">
        {hostRequest ? (
          <ThreadHostRequestCard request={hostRequest} busy={busy} onAnswer={onAnswerHostRequest} />
        ) : null}
        <CommittedNote thread={base} />
        <ProblemNote thread={base} />
        {integration ? (
          <IntegrationNote
            integration={integration}
            busy={busy}
            onResolve={onResolve}
            onApplyMarked={onApplyMarked}
          />
        ) : null}
        {base.status === "failed" && base.error ? (
          <ThreadErrorCard
            error={base.error}
            busy={busy}
            models={models}
            currentModel={currentModel}
            onRetry={onRetry}
          />
        ) : base.detail && !live ? (
          <p className={`thread-detail tone-${look.tone}`}>{base.detail}</p>
        ) : null}
        {thread?.check_output && !live ? (
          <details className="thread-check-output" open>
            <summary>Check output</summary>
            <pre>{thread.check_output}</pre>
          </details>
        ) : null}

        <section className="thread-section">
          <h3>
            {live ? <Loader2 size={ICON} className="super-spin" /> : null}
            {live ? "What it is doing" : "Steps"}
          </h3>
          {activity.length === 0 ? (
            <p className="super-muted">
              {live ? "Starting…" : "No steps recorded in this Studio session."}
            </p>
          ) : (
            <ol className="thread-steps" ref={stepsRef}>
              {activity.map((item, idx) => (
                <li key={`${item.at}-${idx}`} className={`thread-step kind-${item.kind}`}>
                  {item.text}
                </li>
              ))}
            </ol>
          )}
          {live && base.current_step ? (
            <p className="thread-now">
              Now: <span>{base.current_step}</span>
            </p>
          ) : null}
        </section>

        {base.status === "failed" && base.branch ? (
          <p className="thread-committed">
            Work so far is kept on <code>{base.branch}</code>. Review diff shows it.
          </p>
        ) : null}

        {report ? (
          <section className="thread-section">
            <div className="thread-section-head">
              <h3>{base.status === "failed" ? "Last message before it stopped" : "Worker's report"}</h3>
              <CopyButton text={report} label="Copy the worker's report" className="timeline-copy" />
            </div>
            <div className="thread-report">
              <SafeMarkdown text={report} />
            </div>
          </section>
        ) : null}

        <section className="thread-section">
          <h3>Instructions</h3>
          <p className="thread-goal">{thread?.goal ?? "…"}</p>
          {thread && thread.follow_ups.length > 0 ? (
            <ul className="thread-follow-ups">
              {thread.follow_ups.map((note, idx) => (
                <li key={idx}>{note}</li>
              ))}
            </ul>
          ) : null}
          {thread && thread.pending_notes.length > 0 ? (
            <p className="super-muted">
              Waiting to deliver: {thread.pending_notes.join(" · ")}
            </p>
          ) : null}
        </section>

        {thread && thread.conversation.length > 0 ? (
          <details className="thread-section thread-transcript">
            <summary>
              Full worker conversation ({thread.conversation.length})
              <CopyButton
                text={() =>
                  thread.conversation
                    .map((row) => (row.role === "step" ? `- ${row.text}` : `**${row.role}:**\n\n${row.text}`))
                    .join("\n\n")
                }
                label="Copy the worker conversation as Markdown"
                className="btn-secondary thread-copy-transcript"
              >
                Copy
              </CopyButton>
            </summary>
            <ol>
              {thread.conversation.map((row, idx) => (
                <li key={idx} className={`transcript-${row.role}`}>
                  <span className="transcript-role">{row.role === "step" ? "→" : row.role}</span>
                  <span className="transcript-text">{row.text}</span>
                </li>
              ))}
            </ol>
          </details>
        ) : null}
      </div>

      <div className="thread-message">
        <p className="thread-message-target">
          To this thread only: <strong>{base.title}</strong>
          <span className="super-muted"> · {messageHint(base.status)}</span>
        </p>
        <PromptComposer
          sessionId={`thread:${base.id}`}
          inputId={`thread-prompt-${base.id}`}
          inputLabel={`Message thread ${base.title}`}
          enabled={!busy}
          promptRunning={false}
          availableCommands={[]}
          configOptions={chips}
          modelHealth={composer?.modelHealth}
          imageInputSupported={false}
          files={composer?.files ?? []}
          mentions={composer?.mentions}
          history={[]}
          draftStore={composer?.draftStore}
          onChangeConfig={composer?.onChangeConfig ?? (() => undefined)}
          onSend={(text, _images, context) => {
            const extra = contextAsText(context);
            const message = [text.trim(), extra].filter(Boolean).join("\n\n");
            if (message) void onMessage(message);
          }}
          onCancel={() => undefined}
          placeholder={`Tell “${base.title}” what to do next`}
        />
      </div>
    </div>
  );
}

interface SettingsProps {
  settings: ThreadSettings | null;
  modelLabel: string;
  onSave: (verifyCommand: string | null, onReady: OnReady, network?: ThreadNetwork) => Promise<void> | void;
  onClose: () => void;
}

const NETWORK_CHOICES: { value: ThreadNetwork; label: string; hint: string }[] = [
  {
    value: "off",
    label: "No network",
    hint: "Threads build from what is already on this machine, such as your Maven repository, read-only.",
  },
  {
    value: "registries",
    label: "Package registries only",
    hint: "Threads can download dependencies from the package registries of this project, read-only, through the sandbox proxy. Nothing else is reachable.",
  },
];

const ON_READY_CHOICES: { value: OnReady; label: string; hint: string }[] = [
  { value: "ask", label: "Ask me", hint: "Finished threads wait, committed on their branch, until you choose Merge or Open PR." },
  { value: "merge", label: "Merge into my branch", hint: "A finished thread merges with git, unless your own uncommitted changes overlap it." },
  { value: "pull_request", label: "Open a pull request", hint: "A finished thread's branch is pushed and a pull request opens. Your checkout is not touched." },
];

function ThreadSettingsPanel({ settings, modelLabel, onSave, onClose }: SettingsProps) {
  const [value, setValue] = useState(settings?.verify_command ?? settings?.configured_verify_command ?? "");
  const configured = settings?.configured_verify_command ?? "";
  const [onReady, setOnReady] = useState<OnReady>(settings?.on_ready ?? "ask");
  const [network, setNetwork] = useState<ThreadNetwork>(settings?.network ?? "off");
  return (
    <form
      className="thread-settings"
      aria-label="Thread settings"
      onSubmit={(ev) => {
        ev.preventDefault();
        void onSave(value.trim() === configured ? null : value.trim(), onReady, network);
        onClose();
      }}
    >
      <label htmlFor="thread-check-command">Check each thread with</label>
      <div className="thread-settings-row">
        <input
          id="thread-check-command"
          className="super-input"
          placeholder="Command, for example pytest -q"
          value={value}
          onChange={(ev) => setValue(ev.target.value)}
        />
        <button type="submit" className="super-btn super-btn-primary">
          Save
        </button>
      </div>
      <p className="super-muted">
        {value.trim()
          ? "A thread is ready only when this passes. It runs in a fresh copy of the repo."
          : "No check: threads arrive unchecked and you review each diff yourself."}
        {configured ? ` Config default: ${configured}.` : ""}
      </p>
      <fieldset className="thread-settings-choice">
        <legend>When a thread is done</legend>
        {ON_READY_CHOICES.map((choice) => (
          <label key={choice.value} className="thread-settings-toggle">
            <input
              type="radio"
              name="thread-on-ready"
              value={choice.value}
              checked={onReady === choice.value}
              onChange={() => setOnReady(choice.value)}
            />
            {choice.label}
          </label>
        ))}
      </fieldset>
      <p className="super-muted">
        {ON_READY_CHOICES.find((c) => c.value === onReady)?.hint} Each thread commits its work on its own
        branch first, without asking. This choice is kept for this folder.
      </p>
      <fieldset className="thread-settings-choice">
        <legend>Thread network</legend>
        {NETWORK_CHOICES.map((choice) => (
          <label key={choice.value} className="thread-settings-toggle">
            <input
              type="radio"
              name="thread-network"
              value={choice.value}
              checked={network === choice.value}
              onChange={() => setNetwork(choice.value)}
            />
            {choice.label}
          </label>
        ))}
      </fieldset>
      <p className="super-muted">
        {NETWORK_CHOICES.find((c) => c.value === network)?.hint} Threads stay sandboxed either way.
      </p>
      <p className="super-muted">Threads use this chat's model{modelLabel ? ` (${modelLabel})` : ""}.</p>
    </form>
  );
}

export interface SuperAgentPanelProps {
  /** The Super-Agent conversation, rendered with the Agent panel. */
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
  onApproveThread?: (id: string) => void;
  /** Allow or decline a running thread's request to reach named hosts. */
  onAnswerHostRequest?: (id: string, allow: boolean, requestId: string) => void;
  /** Decisions the Super-Agent waits on that no thread card asks for (#564). */
  inbox?: InboxEntry[];
  onAnswerInbox?: (itemId: string, decision: "approve" | "reject", done: string) => void;
  onFixInbox?: (itemId: string) => void;
  onRetryThread?: (id: string, model?: string, fresh?: boolean) => void;
  onCancelThread?: (id: string) => void;
  onIntegrateThread?: (id: string) => void;
  onOpenThreadPullRequest?: (id: string) => void;
  /** Apply a thread's change to your files as uncommitted edits. */
  onApplyThread?: (id: string) => void;
  /** After a clash: the thread merges your files in and resolves it. */
  onResolveThread?: (id: string) => void;
  /** After a clash: apply with conflict markers for you to fix. */
  onApplyThreadWithMarkers?: (id: string) => void;
  /** Fast-forward your branch after a thread's pull request merged. */
  onPull?: () => void;
  /** Whether the folder is a git repo with a GitHub remote. */
  folder?: ThreadFolder | null;
  /** Turn a plain folder into a git repository with a first commit. */
  onMakeGitRepository?: () => void;
  onReviewThreadDiff?: (thread: SuperThread) => void;
  onSaveSettings?: (
    verifyCommand: string | null,
    onReady: OnReady,
    network?: ThreadNetwork,
  ) => Promise<void> | void;
  onClose: () => void;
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
 * The Super-Agent: a normal chat whose agent starts and manages threads, with
 * the threads always listed above the conversation and openable one by one.
 */
export function SuperAgentPanel({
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
  onApproveThread,
  onAnswerHostRequest,
  threadPaneWidth,
  onThreadPaneWidthChange,
  inbox = [],
  onAnswerInbox,
  onFixInbox,
  onRetryThread,
  onCancelThread,
  onIntegrateThread,
  onOpenThreadPullRequest,
  onApplyThread,
  onResolveThread,
  onApplyThreadWithMarkers,
  onPull,
  folder,
  onMakeGitRepository,
  onReviewThreadDiff,
  onSaveSettings,
  onClose,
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
}: SuperAgentPanelProps) {
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [threadsOpen, setThreadsOpen] = useState(false);
  const [swarmsOpen, setSwarmsOpen] = useState(false);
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
  const threadComposer: ThreadComposerProps = {
    configOptions: chat.configOptions,
    onChangeConfig: chat.onChangeConfig,
    modelHealth: chat.modelHealth,
    files: chat.files,
    mentions: chat.mentions,
    draftStore: chat.draftStore,
  };
  const selected = threads.find((t) => t.id === selectedThreadId) ?? null;
  const detail = threadDetail && threadDetail.id === selectedThreadId ? threadDetail : null;
  const modelOption = chat.configOptions.find((opt) => opt.id === "model");
  const modelChoices = useMemo(
    () => (modelOption?.options ?? []).map((o) => ({ value: o.value, label: o.name || o.value })),
    [modelOption],
  );

  // One header bar: the thread and swarm summaries sit beside New chat, not in bars of their own.
  const showSwarmsToggle = Boolean(onSelectSwarm) && (Boolean(onSetSwarmsEnabled) || swarms.length > 0);
  const headerMiddle =
    threads.length > 0 || showSwarmsToggle ? (
      <>
        {threads.length > 0 ? (
          <ThreadsToggle
            total={threads.length}
            counts={counts}
            unchecked={threads.filter((t) => t.status === "ready" && t.unchecked).length}
            open={threadsOpen}
            onToggle={() => setThreadsOpen((prev) => !prev)}
          />
        ) : null}
        {showSwarmsToggle ? (
          <SwarmsToggle
            swarms={swarms}
            enabled={swarmsEnabled}
            open={swarmsOpen}
            onToggle={() => setSwarmsOpen((prev) => !prev)}
          />
        ) : null}
      </>
    ) : null;

  const headerExtra = (
    <span className="super-header-tools">
      {onSaveSettings ? (
        <button
          type="button"
          className="super-icon-btn"
          aria-label="Thread settings"
          aria-expanded={settingsOpen}
          onClick={() => setSettingsOpen((prev) => !prev)}
        >
          <Settings2 size={15} />
        </button>
      ) : null}
      <button type="button" className="super-icon-btn" aria-label="Close Super-Agent" onClick={onClose}>
        <X size={15} />
      </button>
    </span>
  );

  const topSlot = (
    <>
      {folder && !folder.git ? (
        <div className="folder-not-git" role="note">
          <p>
            <strong>This folder is not a git repository.</strong> Threads work on a private copy kept
            outside it. Bring their work in with <em>Apply to my files</em>.
          </p>
          {onMakeGitRepository ? (
            <button
              type="button"
              className="super-btn"
              title="Run git init and commit the folder's files, so Merge and pull requests work too."
              onClick={onMakeGitRepository}
            >
              Make it a git repository
            </button>
          ) : null}
        </div>
      ) : null}
      {settingsOpen && onSaveSettings ? (
        <ThreadSettingsPanel
          settings={settings}
          modelLabel={modelLabel}
          onSave={onSaveSettings}
          onClose={() => setSettingsOpen(false)}
        />
      ) : null}
      {swarmsOpen && showSwarmsToggle && onSelectSwarm ? (
        <SwarmsPanel
          swarms={swarms}
          enabled={swarmsEnabled}
          selectedId={selectedSwarmId}
          onSelect={(id) => onSelectSwarm(id === selectedSwarmId ? null : id)}
          onSetEnabled={onSetSwarmsEnabled}
        />
      ) : null}
      {onAnswerInbox ? (
        <NeedsYou
          items={inbox}
          busy={busy}
          onAnswer={onAnswerInbox}
          onFix={onFixInbox}
          onOpenThread={(id) => onSelectThread(id)}
        />
      ) : null}
      {threadsOpen && threads.length > 0 ? (
        <ThreadList threads={threads} selectedId={selectedThreadId} onSelect={(id) => onSelectThread(id)} />
      ) : null}
    </>
  );

  const actions = useCallback(
    (thread: SuperThread) => ({
      onOpen: () => onSelectThread(thread.id),
      onReviewDiff: onReviewThreadDiff ? () => onReviewThreadDiff(thread) : undefined,
      onIntegrate: onIntegrateThread ? () => onIntegrateThread(thread.id) : undefined,
      onOpenPullRequest: onOpenThreadPullRequest ? () => onOpenThreadPullRequest(thread.id) : undefined,
      onApply: onApplyThread ? () => onApplyThread(thread.id) : undefined,
      onPull,
      folder,
      onResolve: onResolveThread ? () => onResolveThread(thread.id) : undefined,
      onApplyMarked: onApplyThreadWithMarkers ? () => onApplyThreadWithMarkers(thread.id) : undefined,
    }),
    [
      folder,
      onApplyThread,
      onApplyThreadWithMarkers,
      onIntegrateThread,
      onOpenThreadPullRequest,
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

  const timelineFooter = chat.promptRunning ? null : (
    <ThreadUpdate
      threads={threads}
      chatId={chat.activeSessionId}
      shownInline={shownInline}
      busy={busy}
      integrations={integrations}
      actions={actions}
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
      onBack={() => closeTab(selectedThreadId)}
      onMessage={(text) => onMessageThread(selectedThreadId, text)}
      onApprove={onApproveThread ? () => onApproveThread(selectedThreadId) : undefined}
      onAnswerHostRequest={
        onAnswerHostRequest
          ? (allow, requestId) => onAnswerHostRequest(selectedThreadId, allow, requestId)
          : undefined
      }
      onCancel={onCancelThread ? () => onCancelThread(selectedThreadId) : undefined}
      onIntegrate={onIntegrateThread ? () => onIntegrateThread(selectedThreadId) : undefined}
      onOpenPullRequest={onOpenThreadPullRequest ? () => onOpenThreadPullRequest(selectedThreadId) : undefined}
      onApply={onApplyThread ? () => onApplyThread(selectedThreadId) : undefined}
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
      models={modelChoices}
      currentModel={modelOption?.currentValue ?? ""}
    />
  ) : null;
  const threadPanel =
    swarmView || openIds.length === 0 ? undefined : (
      <div className="thread-tabs-pane">
        <div className="thread-tabs" role="tablist" aria-label="Open threads">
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
    <AgentPanel
      {...chat}
      timeline={timeline}
      className="super-panel super-slot"
      title="Super-Agent"
      ariaLabel="Super-Agent"
      assistantLabel="Super-Agent"
      starterPrompts={SUPER_STARTERS}
      emptyIntro="Tell the Super-Agent what you want. It answers, or splits the work into threads that run in parallel, then follows them for you."
      headerMiddle={headerMiddle}
      headerExtra={headerExtra}
      topSlot={topSlot}
      bodyOverride={swarmView}
      sidePanel={threadPanel}
      sideWidth={threadPaneWidth}
      onSideWidthChange={onThreadPaneWidthChange}
      minimalChrome
      renderToolCall={renderToolCall}
      timelineFooter={timelineFooter}
      onDryRun={undefined}
      composerPlaceholder="Ask the Super-Agent for a change, a status, or to steer a thread"
    />
  );
}
