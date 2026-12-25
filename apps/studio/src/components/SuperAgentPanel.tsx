import { formatCost, formatTokens } from "./RunMeter";
import { ThreadHostRequestCard } from "./ThreadHostRequest";
import { ThreadSpecNote } from "./ThreadSpecNote";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  ArrowDownToLine,
  FileDown,
  MoreHorizontal,
  CheckCircle2,
  ChevronRight,
  CircleSlash,
  MessageSquareText,
  Clock,
  FileDiff,
  GitMerge,
  Wand2,
  Layers,
  Loader2,
  Play,
  RotateCcw,
  ShieldAlert,
  Undo2,
  ExternalLink,
  GitPullRequest,
  X,
  XCircle,
} from "lucide-react";
import { GitHubSignInCard } from "./GitHubSignInCard";
import type { SessionConfigSelectOption } from "../types/acp";
import { GroupedOptions } from "./ModelPicker";
import type { AgentPanelProps } from "./AgentPanel";
import { TurnMenu, type TurnMenuProps } from "./RewindMenu";
import { ThreadBatchBar, hasBatchBar, threadsToApply } from "./ThreadBatchBar";
import { CopyButton } from "./CopyButton";
import { PromptComposer } from "./PromptComposer";
import { contextAsText } from "../utils/mentions";
import type { ToolCallEntry } from "./ToolCallCard";
import type { TimelineEntry } from "../hooks/useAcpSession";
import { SafeMarkdown } from "./SafeMarkdown";
import { TextWithSettingsLinks, ThreadNetworkNote } from "./ThreadSettingsLink";
import type {
  SuperThread,
  SuperThreadDetail,
  ThreadBatch,
  ThreadError,
  ThreadFolder,
  GitHubSignInChoice,
  ThreadIntegration,
  ThreadStatus,
} from "../types/workspace";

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
  /** Threads and decisions waiting for an answer; the same number as on the Chat button. */
  waiting: number;
  working: number;
  open: boolean;
  onToggle: () => void;
}

/** The parts of the threads menu, which share one place under the top bar. */
export type ThreadsTab = "threads" | "swarms" | "settings";

/**
 * The one thread control in the top bar: how many need you, else how many
 * work. Everything else about threads is in the menu it opens.
 */
export function ThreadsToggle({ total, waiting, working, open, onToggle }: ThreadsToggleProps) {
  return (
    <button
      type="button"
      className="thread-list-head"
      aria-expanded={open}
      aria-controls="super-threads-menu"
      title={open ? "Close the threads menu" : "Every thread with its status, swarms and thread settings"}
      onClick={onToggle}
    >
      <Layers size={15} strokeWidth={1.75} aria-hidden="true" />
      <span>Threads</span>
      {total > 0 ? <span className="thread-list-total">{total}</span> : null}
      {waiting > 0 ? (
        <span className="thread-count tone-warn" title={`${waiting} ${waiting === 1 ? "needs" : "need"} you`}>
          <ShieldAlert size={ICON} aria-hidden="true" />
          {waiting}
          <span className="thread-count-label">{waiting === 1 ? " needs you" : " need you"}</span>
        </span>
      ) : working > 0 ? (
        <span className="thread-count tone-info" title={`${working} working`}>
          <Loader2 size={ICON} className="super-spin" aria-hidden="true" />
          {working}
          <span className="thread-count-label"> working</span>
        </span>
      ) : null}
    </button>
  );
}

interface ThreadsMenuProps {
  tab: ThreadsTab;
  onTab: (tab: ThreadsTab) => void;
  onClose: () => void;
  counts: Partial<Record<ThreadStatus, number>>;
  unchecked?: number;
  /** The menu's parts; one without content has no tab. */
  parts: Partial<Record<ThreadsTab, ReactNode>>;
  /** Whether swarms are on in this folder, shown on their tab. */
  swarmsEnabled?: boolean;
}

/** What the top bar's Threads button opens: the threads, the swarms and the thread settings. */
export function ThreadsMenu({ tab, onTab, onClose, counts, unchecked, parts, swarmsEnabled = false }: ThreadsMenuProps) {
  return (
    <div className="threads-menu" id="super-threads-menu">
      <div className="threads-menu-head">
        <div className="threads-menu-tabs" role="group" aria-label="Threads menu">
          {parts.threads ? (
            <button type="button" aria-pressed={tab === "threads"} onClick={() => onTab("threads")}>
              All threads
            </button>
          ) : null}
          {parts.swarms ? (
            <button type="button" aria-pressed={tab === "swarms"} onClick={() => onTab("swarms")}>
              Swarms
              {swarmsEnabled ? null : <span className="swarms-off">off</span>}
              <span className="experimental-badge">Experimental</span>
            </button>
          ) : null}
          {parts.settings ? (
            <button type="button" aria-pressed={tab === "settings"} onClick={() => onTab("settings")}>
              Thread settings
            </button>
          ) : null}
        </div>
        {tab === "threads" ? <ThreadCounts counts={counts} unchecked={unchecked} /> : null}
        <button type="button" className="super-icon-btn" aria-label="Close the threads menu" onClick={onClose}>
          <X size={ICON} />
        </button>
      </div>
      {parts[tab]}
    </div>
  );
}

interface ThreadListProps {
  threads: SuperThread[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}

/** Every thread with its live status; opened from the top bar's Threads button. */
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


/** Statuses that need an action. An answer from an earlier chat was already given there. */
const NEEDS_ACTION: ReadonlySet<ThreadStatus> = new Set(["needs_you", "conflict", "ready", "failed"]);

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
  /** Let a waiting thread run; for one that waits on an old branch, start it anyway. */
  onApprove?: () => void;
  /** After a failed rerun: go back to the earlier finished work. */
  onUseEarlierResult?: () => void;
  /** After a failed check: run only the check again, on the kept change. */
  onRecheck?: () => void;
  onReviewDiff?: () => void;
  onIntegrate?: () => void;
  onOpenPullRequest?: () => void;
  onSignIn?: (choice: GitHubSignInChoice) => Promise<void>;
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
 * merged with yours. Everything else is in the menu: a local git merge waits
 * there, with the reason, while your own uncommitted changes would block it.
 *
 * On a card (`compact`), Apply is in the menu too: the line under the cards
 * applies every finished thread at once.
 */
function LandActions({
  thread,
  busy,
  folder,
  compact = false,
  onIntegrate,
  onOpenPullRequest,
  onApply,
  onPull,
}: {
  thread: SuperThread;
  busy: boolean;
  folder?: ThreadFolder | null;
  compact?: boolean;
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
  const applyFirst = !pr && !compact && Boolean(onApply);
  const applyButton = applyFirst ? (
    <button
      type="button"
      className="super-btn super-btn-primary"
      disabled={busy}
      title="Add this change to your files as uncommitted edits, merged with your own. Nothing is committed."
      onClick={onApply}
    >
      <FileDown size={ICON} /> Apply to my files
    </button>
  ) : null;
  const more: TurnMenuProps["choices"] = [];
  if (onApply && !applyFirst) {
    more.push({
      key: "apply",
      title: "Apply only this thread",
      detail: "Add its change to your files as uncommitted edits.",
      run: onApply,
    });
  }
  if (onIntegrate && git && !thread.pr_url) {
    more.push({
      key: "merge",
      title: "Merge with git",
      detail: blocked ? `Waits: ${blocked}` : "Merge its branch into your current branch, as a commit.",
      disabled: Boolean(blocked),
      run: onIntegrate,
    });
  }
  return (
    <>
      {pr}
      {applyButton}
      {more.length > 0 ? (
        <TurnMenu
          label="More"
          icon={MoreHorizontal}
          iconOnly
          menuLabel={`More ways to bring in ${thread.title}`}
          title="More ways to bring this in"
          disabled={busy}
          choices={more}
          triggerClass="super-btn super-btn-quiet"
        />
      ) : null}
    </>
  );
}

/** For a thread that waits because the branch is behind: update first, or start on the old code. */
function BehindActions({
  thread,
  busy,
  onPull,
  onApprove,
}: {
  thread: SuperThread;
  busy: boolean;
  onPull?: () => void;
  onApprove?: () => void;
}) {
  if (!thread.behind) return null;
  return (
    <>
      {onPull ? (
        <button
          type="button"
          className="super-btn super-btn-primary"
          disabled={busy}
          title={`Bring ${thread.behind.branch} up to date with ${thread.behind.upstream}, then start. Your uncommitted changes are never overwritten.`}
          onClick={onPull}
        >
          <ArrowDownToLine size={ICON} /> Update and start
        </button>
      ) : null}
      {onApprove ? (
        <button
          type="button"
          className="super-btn"
          disabled={busy}
          title="Start from your files as they are now."
          onClick={onApprove}
        >
          <Play size={ICON} /> Start anyway
        </button>
      ) : null}
    </>
  );
}

/** For a thread whose check failed and whose change is kept: continue it, or only check it again. */
function FailedCheckActions({
  thread,
  busy,
  onFix,
  onRecheck,
}: {
  thread: SuperThread;
  busy: boolean;
  onFix?: () => void;
  onRecheck?: () => void;
}) {
  if (!thread.can_recheck) return null;
  return (
    <>
      {onFix ? (
        <button
          type="button"
          className="super-btn super-btn-primary"
          disabled={busy}
          title="The worker continues from its change, with the output of the check."
          onClick={onFix}
        >
          <Play size={ICON} /> Try to fix
        </button>
      ) : null}
      {onRecheck ? (
        <button
          type="button"
          className="super-btn"
          disabled={busy}
          title="Run only the check again, on the same change. Use it when the problem was not in the code."
          onClick={onRecheck}
        >
          <RotateCcw size={ICON} /> Check again
        </button>
      ) : null}
    </>
  );
}

/** For a failed rerun: the way back to what an earlier run finished. */
function EarlierResultAction({
  thread,
  busy,
  onUse,
}: {
  thread: SuperThread;
  busy: boolean;
  onUse?: () => void;
}) {
  if (!thread.earlier_result || !onUse) return null;
  return (
    <button
      type="button"
      className="super-btn"
      disabled={busy}
      title="This run failed, but an earlier one finished. Go back to its work to review it or open a pull request."
      onClick={onUse}
    >
      <Undo2 size={ICON} /> Use earlier result
    </button>
  );
}

/** Where the work is. */
function CommittedNote({ thread }: { thread: SuperThread }) {
  if (thread.can_recheck && thread.branch) {
    return (
      <p className="thread-committed">
        Its change is kept on <code>{thread.branch}</code>. It cannot land until its check passes.
      </p>
    );
  }
  if (!isCommitted(thread) || !thread.branch) return null;
  return (
    <p className="thread-committed">
      Committed on <code>{thread.branch}</code>
      {thread.pr_url ? ". A pull request is open for it." : null}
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
              <TextWithSettingsLinks text={problem.detail} />
            </span>
          ) : (
            <details key={idx} className="thread-problem-more">
              <summary className="thread-problem-detail">{short}</summary>
              <span className="thread-problem-detail">
                <TextWithSettingsLinks text={problem.detail} />
              </span>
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
  onSignIn,
  onResolve,
  onApplyMarked,
}: {
  integration: ThreadIntegration;
  busy?: boolean;
  onSignIn?: (choice: GitHubSignInChoice) => Promise<void>;
  onResolve?: () => void;
  onApplyMarked?: () => void;
}) {
  if (integration.sign_in && onSignIn) {
    return <GitHubSignInCard detail={integration.detail} offer={integration.sign_in} onSignIn={onSignIn} />;
  }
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
  models?: SessionConfigSelectOption[];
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
                  <GroupedOptions options={models} />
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
  onApprove,
  onUseEarlierResult,
  onRecheck,
  onReviewDiff,
  onIntegrate,
  onSignIn,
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
          {isActive(thread) && thread.step_progress ? (
            <span className="thread-card-progress">{thread.step_progress}</span>
          ) : null}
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
        <BehindActions thread={thread} busy={busy} onPull={onPull} onApprove={onApprove} />
        <FailedCheckActions thread={thread} busy={busy} onFix={onApprove} onRecheck={onRecheck} />
        <EarlierResultAction thread={thread} busy={busy} onUse={onUseEarlierResult} />
        <LandActions
          thread={thread}
          busy={busy}
          folder={folder}
          compact
          onIntegrate={onIntegrate}
          onOpenPullRequest={onOpenPullRequest}
          onApply={onApply}
          onPull={onPull}
        />
      </div>
      <CommittedNote thread={thread} />
      <ThreadSpecNote thread={thread} />
      <ProblemNote thread={thread} />
      <ThreadNetworkNote thread={thread} />
      {integration ? (
        <IntegrationNote
          integration={integration}
          busy={busy}
          onSignIn={onSignIn}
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

/**
 * "Threads finished. 2 merged into your branch. Waiting for you: 1 needs you."
 * With `batched`, the Apply line below says what is committed, so this leaves it out.
 */
export function updateSentence(threads: SuperThread[], batched = false): string {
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
    checkedReady && !batched ? `${checkedReady} committed, to open a PR, merge or apply` : "",
    uncheckedReady && !batched ? `${uncheckedReady} committed but unchecked, to review before you merge` : "",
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

/** "From earlier chats: 4 need you, 2 to merge or apply, 1 failed." The first number matches the badge. */
export function earlierSentence(threads: SuperThread[]): string {
  const count = (status: ThreadStatus) => threads.filter((t) => t.status === status).length;
  const toPull = threads.filter((t) => t.needs_pull).length;
  const unchecked = threads.filter((t) => t.status === "ready" && t.unchecked).length;
  const parts = [
    count("needs_you") ? `${count("needs_you")} ${count("needs_you") === 1 ? "needs" : "need"} you` : "",
    count("ready") > unchecked ? `${count("ready") - unchecked} to merge or apply` : "",
    unchecked ? `${unchecked} unchecked, to review` : "",
    count("conflict") ? `${count("conflict")} with a merge conflict` : "",
    toPull ? `${toPull} to pull` : "",
    count("failed") ? `${count("failed")} failed` : "",
  ].filter(Boolean);
  return `From earlier chats: ${parts.join(", ")}.`;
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
  folder?: ThreadFolder | null;
  /** The last threads applied together, for its progress and Undo. */
  batch?: ThreadBatch | null;
  onApplyAll?: (threadIds: string[], skipCheck?: boolean) => void;
  onReviewAll?: (threads: SuperThread[]) => void;
  onUndoApply?: () => void;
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
export function ThreadUpdate({
  threads,
  shownInline,
  busy,
  integrations,
  actions,
  chatId,
  folder,
  batch,
  onApplyAll,
  onReviewAll,
  onUndoApply,
}: ThreadUpdateProps) {
  const [showEarlier, setShowEarlier] = useState(false);
  const working = threads.filter(isActive);
  const allWaiting = threads.filter(
    (t) => !isActive(t) && (NEEDS_USER.has(t.status) || justMerged(t) || Boolean(t.needs_pull)),
  );
  const waiting = allWaiting.filter((t) => inChat(t, chatId, shownInline));
  const earlier = allWaiting.filter(
    (t) => !inChat(t, chatId, shownInline) && (NEEDS_ACTION.has(t.status) || Boolean(t.needs_pull)),
  );
  const shown = working.length > 0 ? [...working, ...waiting] : waiting;
  // Apply all takes the threads on screen: an earlier chat's count only once they are shown.
  const ready = onApplyAll ? threadsToApply(showEarlier ? [...waiting, ...earlier] : waiting, folder) : [];
  const showBar = hasBatchBar({ ready, batch, onApply: onApplyAll });
  if (shown.length === 0 && earlier.length === 0 && !showBar) return null;
  const bar = (
    <ThreadBatchBar
      ready={ready}
      batch={batch}
      busy={busy}
      onApply={onApplyAll}
      onReview={onReviewAll}
      onUndo={onUndoApply}
    />
  );
  const sentence = updateSentence(shown, ready.length > 0);
  const cards = shown.filter((t) => !shownInline?.has(t.id));
  const earlierNote =
    earlier.length === 0 ? null : (
      <div className="thread-update-earlier">
        <span>
          {earlierSentence(earlier)}
        </span>
        <button type="button" className="link-button" onClick={() => setShowEarlier((v) => !v)}>
          {showEarlier ? "Hide them" : "Show them"}
        </button>
      </div>
    );
  if (shown.length === 0) {
    return (
      <section className="thread-update" aria-label="Thread update">
        {bar}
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
      {/* When the Apply line says it all, "Threads finished." alone adds nothing. */}
      {ready.length > 0 && sentence === "Threads finished." ? null : (
        <p className="thread-update-text">{sentence}</p>
      )}
      {bar}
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
  onMessage: (text: string) => Promise<void> | void;
  /** Take back a message the thread has not received yet. */
  onWithdrawMessage?: (text: string) => void;
  onApprove?: () => void;
  /** Answer the running worker's request to reach named hosts. */
  onAnswerHostRequest?: (allow: boolean, requestId: string) => void;
  onCancel?: () => void;
  onIntegrate?: () => void;
  onOpenPullRequest?: () => void;
  onSignIn?: (choice: GitHubSignInChoice) => Promise<void>;
  onApply?: () => void;
  onPull?: () => void;
  onUseEarlierResult?: () => void;
  /** After a failed check: run only the check again, on the kept change. */
  onRecheck?: () => void;
  folder?: ThreadFolder | null;
  onResolve?: () => void;
  onApplyMarked?: () => void;
  onReviewDiff?: () => void;
  /** Run a failed or stopped thread again, optionally on another model or from scratch. */
  onRetry?: (model?: string, fresh?: boolean) => void;
  /** Models the recovery card offers, and the one picked now. */
  models?: SessionConfigSelectOption[];
  currentModel?: string;
  /** The same prompt box as the Agent's: model chip, @ context and drafts. */
  composer?: ThreadComposerProps;
}

/** What a thread's prompt box shares with the Super-Agent's. */
export type ThreadComposerProps = Pick<
  AgentPanelProps,
  "configOptions" | "onChangeConfig" | "modelHealth" | "keylessProviders" | "files" | "mentions" | "draftStore"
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
  onMessage,
  onWithdrawMessage,
  onApprove,
  onAnswerHostRequest,
  onCancel,
  onIntegrate,
  onSignIn,
  onOpenPullRequest,
  onApply,
  onPull,
  onUseEarlierResult,
  onRecheck,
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
  // The list refreshes live, so it shows the running command before the detail does.
  const latest = summary ?? thread;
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
        <p className="thread-empty">This thread is no longer listed.</p>
      </div>
    );
  }
  const look = statusLook(base.status, base.unchecked, base.no_change, base.landed, base.needs_pull);
  const live = isActive(base);
  // An answered thread is over: there is nothing left to cancel.
  const canCancel = !["merged", "failed", "cancelled", "answered"].includes(base.status);

  const chips = (composer?.configOptions ?? []).filter((opt) => THREAD_CHIPS.has(opt.id));

  return (
    <div className="thread-view" aria-label={`Thread ${base.title}`}>
      {/* The tab above names the thread and closes it, so its state and actions share the first line. */}
      <h2 className="sr-only">{base.title}</h2>
      <div className="thread-view-body">
        <div className="thread-view-head">
          <div className="thread-view-meta">
            <span className={`thread-badge tone-${look.tone}`}>
              {look.icon}
              {look.label}
            </span>
            <span title={KIND_HINTS[base.kind]}>
              {READ_ONLY_KINDS.has(base.kind) ? `${base.kind}, read-only` : base.kind}
            </span>
            {base.attempts > 1 ? <span>attempt {base.attempts}</span> : null}
            {base.started_at ? (
              <span>{formatElapsed(base.started_at, base.finished_at, now)}</span>
            ) : null}
            {latest?.tokens ? (
              <span title="What this thread's model used, all runs together">
                {formatTokens(latest.tokens)} tokens{latest.cost_usd ? ` · ${formatCost(latest.cost_usd)}` : ""}
              </span>
            ) : null}
          </div>
          <div className="thread-actions">
        <BehindActions thread={base} busy={busy} onPull={onPull} onApprove={onApprove} />
        <FailedCheckActions thread={base} busy={busy} onFix={onApprove} onRecheck={onRecheck} />
        <EarlierResultAction thread={base} busy={busy} onUse={onUseEarlierResult} />
        {(base.waits_for_budget ||
          (base.status === "needs_you" && !hostRequest && !base.behind && !base.can_recheck)) &&
        onApprove ? (
          <button
            type="button"
            className={base.waits_for_budget ? "super-btn" : "super-btn super-btn-primary"}
            disabled={busy}
            onClick={onApprove}
          >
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
        </div>
        {hostRequest ? (
          <ThreadHostRequestCard request={hostRequest} busy={busy} onAnswer={onAnswerHostRequest} />
        ) : null}
        <CommittedNote thread={base} />
        <ThreadSpecNote thread={summary ?? base} />
        <ProblemNote thread={base} />
        <ThreadNetworkNote thread={summary ?? base} />
        {integration ? (
          <IntegrationNote
            integration={integration}
            busy={busy}
            onSignIn={onSignIn}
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

        {live || activity.length > 0 ? (
        <section className="thread-section">
          <h3>
            {live ? <Loader2 size={ICON} className="super-spin" /> : null}
            {live ? "What it is doing" : "Steps"}
          </h3>
          {activity.length === 0 ? (
            <p className="super-muted">
              Starting…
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
          {live && latest?.current_step ? (
            <p className="thread-now">
              Now: <span>{latest.current_step}</span>
            </p>
          ) : null}
          {live && latest?.step_progress ? <p className="thread-progress">{latest.step_progress}</p> : null}
          {live && latest?.step_output ? (
            <pre className="thread-output" aria-label="Live output" tabIndex={0}>
              {latest.step_output}
            </pre>
          ) : null}
        </section>
        ) : null}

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
            <div className="thread-waiting">
              <p className="super-muted">Waiting to deliver when this attempt ends. The thread then runs again.</p>
              <ul>
                {thread.pending_notes.map((note, idx) => (
                  <li key={idx}>
                    <span>{note}</span>
                    {onWithdrawMessage ? (
                      <button
                        type="button"
                        className="super-btn"
                        disabled={busy}
                        aria-label={`Remove waiting message: ${note}`}
                        onClick={() => onWithdrawMessage(note)}
                      >
                        <X size={ICON} /> Remove
                      </button>
                    ) : null}
                  </li>
                ))}
              </ul>
            </div>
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
          <span className="super-muted">
            {" "}
            · {base.behind ? "It gets your message when it starts."
              : base.can_recheck
                ? "It continues from its change with your message."
                : messageHint(base.status)}
          </span>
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
          keylessProviders={composer?.keylessProviders}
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
