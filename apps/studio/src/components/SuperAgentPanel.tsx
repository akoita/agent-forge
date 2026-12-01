import { useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  CircleSlash,
  Clock,
  FileDiff,
  GitMerge,
  Loader2,
  Play,
  Send,
  Settings2,
  ShieldAlert,
  X,
  XCircle,
} from "lucide-react";
import { AgentPanel, type AgentPanelProps, type StarterPrompt } from "./AgentPanel";
import { SafeMarkdown } from "./SafeMarkdown";
import type {
  SuperThread,
  SuperThreadDetail,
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
export function statusLook(status: ThreadStatus, unchecked = false): StatusLook {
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
        ? { label: "Ready, unchecked", tone: "warn", icon: <AlertTriangle size={ICON} /> }
        : { label: "Ready", tone: "success", icon: <CheckCircle2 size={ICON} /> };
    case "conflict":
      return { label: "Conflict", tone: "warn", icon: <GitMerge size={ICON} /> };
    case "merged":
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
const COUNT_ORDER: ThreadStatus[] = ["needs_you", "running", "checking", "queued", "ready", "conflict", "failed"];

function ThreadCounts({ counts }: { counts: Partial<Record<ThreadStatus, number>> }) {
  const parts = COUNT_ORDER.filter((status) => (counts[status] ?? 0) > 0);
  if (parts.length === 0) return null;
  return (
    <span className="thread-counts">
      {parts.map((status) => {
        const look = statusLook(status);
        return (
          <span key={status} className={`thread-count tone-${look.tone}`}>
            {look.icon}
            {counts[status]} {look.label.toLowerCase()}
          </span>
        );
      })}
    </span>
  );
}

interface ThreadListProps {
  threads: SuperThread[];
  counts: Partial<Record<ThreadStatus, number>>;
  selectedId: string | null;
  onSelect: (id: string) => void;
}

/** Compact, always-visible list of threads with live status. */
export function ThreadList({ threads, counts, selectedId, onSelect }: ThreadListProps) {
  const [collapsed, setCollapsed] = useState(false);
  const now = useNow(threads.some(isActive));
  return (
    <section className="thread-list" aria-label="Threads">
      <button
        type="button"
        className="thread-list-head"
        aria-expanded={!collapsed}
        onClick={() => setCollapsed((prev) => !prev)}
      >
        {collapsed ? <ChevronRight size={ICON} /> : <ChevronDown size={ICON} />}
        <span className="thread-list-title">Threads</span>
        <span className="thread-list-total">{threads.length}</span>
        <ThreadCounts counts={counts} />
      </button>
      {collapsed ? null : threads.length === 0 ? (
        <p className="thread-empty">
          No threads yet. Ask for a change below and the Super-Agent starts threads here. Each one
          works in its own copy of the repo until you integrate it.
        </p>
      ) : (
        <ul className="thread-rows">
          {threads.map((thread) => {
            const look = statusLook(thread.status, thread.unchecked);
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

interface ThreadViewProps {
  thread: SuperThreadDetail | null;
  /** Summary from the list, shown while the detail loads. */
  summary: SuperThread | null;
  busy: boolean;
  onBack: () => void;
  onMessage: (text: string) => Promise<void> | void;
  onApprove?: () => void;
  onCancel?: () => void;
  onIntegrate?: () => void;
  onReviewDiff?: () => void;
}

function messageHint(status: ThreadStatus): string {
  switch (status) {
    case "running":
    case "checking":
      return "It gets your message when its current attempt ends.";
    case "queued":
      return "It starts with your message added.";
    case "needs_you":
      return "Sending approves it and runs it with your message.";
    case "ready":
    case "conflict":
      return "It runs again from a fresh copy with your message.";
    default:
      return "It continues in a new thread with your message.";
  }
}

/** One thread, opened: live steps, the worker's report, its goal, and a way to step in. */
export function ThreadView({
  thread,
  summary,
  busy,
  onBack,
  onMessage,
  onApprove,
  onCancel,
  onIntegrate,
  onReviewDiff,
}: ThreadViewProps) {
  const base = thread ?? summary;
  const [draft, setDraft] = useState("");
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
            <ArrowLeft size={ICON} /> Chat
          </button>
        </div>
        <p className="thread-empty">This thread is no longer listed.</p>
      </div>
    );
  }
  const look = statusLook(base.status, base.unchecked);
  const live = isActive(base);
  const canIntegrate = base.status === "ready" || base.status === "conflict";
  const canCancel = !["merged", "failed", "cancelled"].includes(base.status);

  async function submit(ev: FormEvent) {
    ev.preventDefault();
    const text = draft.trim();
    if (!text) return;
    await onMessage(text);
    setDraft("");
  }

  return (
    <div className="thread-view" aria-label={`Thread ${base.title}`}>
      <div className="thread-view-head">
        <button type="button" className="super-btn super-btn-quiet" onClick={onBack}>
          <ArrowLeft size={ICON} /> Chat
        </button>
        <div className="thread-view-title">
          <h2>{base.title}</h2>
          <div className="thread-view-meta">
            <span className={`thread-badge tone-${look.tone}`}>
              {look.icon}
              {look.label}
            </span>
            <span>{base.kind}</span>
            {base.attempts > 0 ? <span>attempt {base.attempts}</span> : null}
            {base.started_at ? (
              <span>{formatElapsed(base.started_at, base.finished_at, now)}</span>
            ) : null}
            <code>{base.id}</code>
          </div>
        </div>
      </div>

      <div className="thread-actions">
        {base.status === "needs_you" && onApprove ? (
          <button type="button" className="super-btn super-btn-primary" disabled={busy} onClick={onApprove}>
            <Play size={ICON} /> Let it run
          </button>
        ) : null}
        {base.branch && onReviewDiff ? (
          <button type="button" className="super-btn" disabled={busy} onClick={onReviewDiff}>
            <FileDiff size={ICON} /> Review diff
          </button>
        ) : null}
        {canIntegrate && onIntegrate ? (
          <button
            type="button"
            className="super-btn super-btn-primary"
            disabled={busy}
            onClick={onIntegrate}
          >
            <GitMerge size={ICON} /> Integrate
          </button>
        ) : null}
        {canCancel && onCancel ? (
          <button type="button" className="super-btn super-btn-danger" disabled={busy} onClick={onCancel}>
            <X size={ICON} /> {live ? "Stop" : "Cancel"}
          </button>
        ) : null}
      </div>

      <div className="thread-view-body">
        {base.detail && !live ? (
          <p className={`thread-detail tone-${look.tone}`}>{base.detail}</p>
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

        {report ? (
          <section className="thread-section">
            <h3>Worker's report</h3>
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
            <summary>Full worker conversation ({thread.conversation.length})</summary>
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

      <form className="thread-message" onSubmit={(ev) => void submit(ev)}>
        <textarea
          aria-label="Message this thread"
          placeholder="Message this thread…"
          value={draft}
          rows={2}
          onChange={(ev) => setDraft(ev.target.value)}
          onKeyDown={(ev) => {
            if (ev.key === "Enter" && !ev.shiftKey) {
              ev.preventDefault();
              void submit(ev);
            }
          }}
        />
        <div className="thread-message-row">
          <span className="super-muted">{messageHint(base.status)}</span>
          <button type="submit" className="super-btn super-btn-primary" disabled={busy || !draft.trim()}>
            <Send size={ICON} /> Send
          </button>
        </div>
      </form>
    </div>
  );
}

interface SettingsProps {
  settings: ThreadSettings | null;
  modelLabel: string;
  onSave: (verifyCommand: string | null) => Promise<void> | void;
  onClose: () => void;
}

function ThreadSettingsPanel({ settings, modelLabel, onSave, onClose }: SettingsProps) {
  const [value, setValue] = useState(settings?.verify_command ?? settings?.configured_verify_command ?? "");
  const configured = settings?.configured_verify_command ?? "";
  return (
    <form
      className="thread-settings"
      aria-label="Thread settings"
      onSubmit={(ev) => {
        ev.preventDefault();
        void onSave(value.trim() === configured ? null : value.trim());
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
  busy: boolean;
  modelLabel: string;
  onSelectThread: (id: string | null) => void;
  onMessageThread: (id: string, text: string) => Promise<void> | void;
  onApproveThread?: (id: string) => void;
  onCancelThread?: (id: string) => void;
  onIntegrateThread?: (id: string) => void;
  onReviewThreadDiff?: (thread: SuperThread) => void;
  onSaveSettings?: (verifyCommand: string | null) => Promise<void> | void;
  onClose: () => void;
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
  modelLabel,
  onSelectThread,
  onMessageThread,
  onApproveThread,
  onCancelThread,
  onIntegrateThread,
  onReviewThreadDiff,
  onSaveSettings,
  onClose,
}: SuperAgentPanelProps) {
  const [settingsOpen, setSettingsOpen] = useState(false);
  const selected = threads.find((t) => t.id === selectedThreadId) ?? null;
  const detail = threadDetail && threadDetail.id === selectedThreadId ? threadDetail : null;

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
      {settingsOpen && onSaveSettings ? (
        <ThreadSettingsPanel
          settings={settings}
          modelLabel={modelLabel}
          onSave={onSaveSettings}
          onClose={() => setSettingsOpen(false)}
        />
      ) : null}
      <ThreadList
        threads={threads}
        counts={counts}
        selectedId={selectedThreadId}
        onSelect={(id) => onSelectThread(id === selectedThreadId ? null : id)}
      />
    </>
  );

  const bodyOverride = selectedThreadId ? (
    <ThreadView
      thread={detail}
      summary={selected}
      busy={busy}
      onBack={() => onSelectThread(null)}
      onMessage={(text) => onMessageThread(selectedThreadId, text)}
      onApprove={onApproveThread ? () => onApproveThread(selectedThreadId) : undefined}
      onCancel={onCancelThread ? () => onCancelThread(selectedThreadId) : undefined}
      onIntegrate={onIntegrateThread ? () => onIntegrateThread(selectedThreadId) : undefined}
      onReviewDiff={
        onReviewThreadDiff && selected ? () => onReviewThreadDiff(selected) : undefined
      }
    />
  ) : undefined;

  return (
    <AgentPanel
      {...chat}
      className="super-panel super-slot"
      title="Super-Agent"
      ariaLabel="Super-Agent"
      assistantLabel="Super-Agent"
      starterPrompts={SUPER_STARTERS}
      emptyIntro="Tell the Super-Agent what you want. It answers, or splits the work into threads that run in parallel, then follows them for you."
      headerExtra={headerExtra}
      topSlot={topSlot}
      bodyOverride={bodyOverride}
      onDryRun={undefined}
      composerPlaceholder="Ask the Super-Agent for a change, a status, or to steer a thread"
    />
  );
}
