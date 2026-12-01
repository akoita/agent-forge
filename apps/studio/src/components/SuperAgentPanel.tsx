import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  CircleDashed,
  CircleSlash,
  Clock,
  FileDiff,
  GitMerge,
  Loader2,
  Play,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Workflow,
  X,
  XCircle,
} from "lucide-react";
import type {
  SuperAdmissionMode,
  SuperInboxItem,
  SuperStateResponse,
  SuperTicket,
} from "../types/workspace";

interface SuperAgentPanelProps {
  open: boolean;
  connected: boolean;
  state: SuperStateResponse | null;
  loading: boolean;
  /** Provider and model the Agent panel uses; workers run with the same ones. */
  workerModelLabel?: string;
  onRefresh: () => Promise<void> | void;
  onRouteInput: (
    rawText: string,
    admissionMode: SuperAdmissionMode,
    allowQuestion?: boolean,
  ) => Promise<SuperStateResponse | null | void> | SuperStateResponse | null | void;
  onDispatch?: (verifyCommand: string) => Promise<void> | void;
  onCancelTicket?: (ticket: SuperTicket) => Promise<void> | void;
  onAskAgent?: (text: string) => void;
  onResolveInbox: (itemId: string, decision: "approve" | "reject") => Promise<void> | void;
  /** Integrate every checked ready ticket, or exactly `ticketIds` after the user reviewed them. */
  onIntegrateReady: (ticketIds?: string[]) => Promise<void> | void;
  onReviewTicketDiff: (ticket: SuperTicket) => Promise<void> | void;
  onClose: () => void;
}

const SUGGESTED_VERIFY_COMMAND = "pytest -q";

const ADMISSION_HINTS: Record<SuperAdmissionMode, string> = {
  guarded: "High-risk tickets wait for your OK before a worker runs them.",
  strict: "Every ticket that changes code waits for your OK.",
  auto: "Tickets run without asking unless a safety check stops them.",
};

type Tone = "neutral" | "info" | "warn" | "danger" | "success" | "muted";

interface StateLook {
  label: string;
  tone: Tone;
  icon: ReactNode;
}

const ICON_SIZE = 14;

function stateLook(ticket: SuperTicket, running: boolean, runnable: boolean): StateLook {
  switch (ticket.state) {
    case "intake":
    case "triaged":
      return {
        label: "Planning",
        tone: "neutral",
        icon: <CircleDashed size={ICON_SIZE} />,
      };
    case "admitted":
      if (!runnable) {
        return { label: "Waiting", tone: "neutral", icon: <Clock size={ICON_SIZE} /> };
      }
      return {
        label: running ? "Queued" : "Ready to run",
        tone: "neutral",
        icon: <Clock size={ICON_SIZE} />,
      };
    case "dispatched":
      return {
        label: "Working",
        tone: "info",
        icon: <Loader2 size={ICON_SIZE} className="super-spin" />,
      };
    case "verifying":
      return {
        label: "Checking",
        tone: "info",
        icon: <Loader2 size={ICON_SIZE} className="super-spin" />,
      };
    case "ready_for_review":
      return isUnchecked(ticket)
        ? {
            label: "Unchecked",
            tone: "warn",
            icon: <ShieldAlert size={ICON_SIZE} />,
          }
        : {
            label: "Checked",
            tone: "success",
            icon: <ShieldCheck size={ICON_SIZE} />,
          };
    case "integrated":
      return {
        label: "Merged",
        tone: "success",
        icon: <GitMerge size={ICON_SIZE} />,
      };
    case "blocked_on_human":
      return {
        label: "Needs you",
        tone: "warn",
        icon: <AlertTriangle size={ICON_SIZE} />,
      };
    case "conflict":
      return {
        label: "Conflict",
        tone: "danger",
        icon: <AlertTriangle size={ICON_SIZE} />,
      };
    case "failed":
      return {
        label: "Failed",
        tone: "danger",
        icon: <XCircle size={ICON_SIZE} />,
      };
    case "cancelled":
      return {
        label: "Cancelled",
        tone: "muted",
        icon: <CircleSlash size={ICON_SIZE} />,
      };
    default:
      return {
        label: ticket.state.replace(/_/g, " "),
        tone: "neutral",
        icon: <CircleDashed size={ICON_SIZE} />,
      };
  }
}

const CANCELLABLE_STATES = new Set([
  "intake",
  "triaged",
  "admitted",
  "blocked_on_human",
  "ready_for_review",
  "conflict",
]);

type LaneId = "attention" | "active" | "queued" | "review" | "done" | "stopped";

const LANES: { id: LaneId; title: string; collapsed?: boolean }[] = [
  { id: "attention", title: "Needs you" },
  { id: "active", title: "In progress" },
  { id: "review", title: "Ready for review" },
  { id: "queued", title: "Queued" },
  { id: "done", title: "Merged", collapsed: true },
  { id: "stopped", title: "Stopped", collapsed: true },
];

function laneOf(ticket: SuperTicket): LaneId {
  switch (ticket.state) {
    case "blocked_on_human":
    case "conflict":
      return "attention";
    case "dispatched":
    case "verifying":
      return "active";
    case "ready_for_review":
      return "review";
    case "integrated":
      return "done";
    case "failed":
    case "cancelled":
      return "stopped";
    default:
      return "queued";
  }
}

function isUnchecked(ticket: SuperTicket): boolean {
  return ticket.metadata?.verification_reason === "unverified";
}

function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

function formatScope(globs: string[]): string {
  const cleaned = globs.filter((glob) => glob.trim());
  if (cleaned.length === 0 || (cleaned.length === 1 && cleaned[0] === "**")) {
    return "Whole repository";
  }
  return cleaned.join(", ");
}

/** One line under a ticket title that says what is happening and what comes next. */
function ticketHint(
  ticket: SuperTicket,
  runnable: boolean,
  running: boolean,
  titles: Map<string, string>,
): string {
  switch (ticket.state) {
    case "intake":
      return "Being planned.";
    case "triaged":
      return "Waiting for an admission decision.";
    case "admitted":
      if (!runnable) {
        const deps = ticket.depends_on.map((dep) => titles.get(dep) ?? dep).join(", ");
        return `Waits for ${deps} to be integrated.`;
      }
      return running
        ? "Starts when a worker is free. Tickets that touch the same files run one at a time."
        : "Choose Run to start a worker.";
    case "dispatched":
      return "A worker is making the change in its own worktree.";
    case "verifying":
      return "Running the check on a clean copy of the change.";
    case "ready_for_review":
      return isUnchecked(ticket)
        ? "No check ran. Review the diff, then integrate it yourself."
        : "The check passed. Review the diff, then integrate.";
    case "integrated":
      return "Merged into your branch.";
    case "blocked_on_human":
      return "Waiting for your answer above.";
    case "conflict":
      return "Clashed with another change. Review it or cancel it.";
    case "failed":
      return ticket.blocked_reason || "The worker stopped.";
    case "cancelled":
      return "Cancelled.";
    default:
      return "";
  }
}

interface InboxCopy {
  title: string;
  body: string;
  approve: string;
  reject: string;
}

function isCheckFailure(item: SuperInboxItem): boolean {
  return item.options.includes("retry") || /verification failed$/i.test(item.summary);
}

function inboxCopy(item: SuperInboxItem, ticketTitle: string): InboxCopy {
  const name = ticketTitle || item.summary;
  if (isCheckFailure(item)) {
    return {
      title: `The check failed on “${name}”`,
      body: "Run again gives the worker another try with the check output. Cancel drops the ticket.",
      approve: "Run again",
      reject: "Cancel ticket",
    };
  }
  if (item.kind === "conflict") {
    return {
      title: `“${name}” clashed with another change`,
      body: "Run again redoes the ticket on top of the latest code. Cancel drops it.",
      approve: "Run again",
      reject: "Cancel ticket",
    };
  }
  if (item.kind === "approval") {
    return {
      title: `“${name}” needs your OK to run`,
      body: "Allow lets a worker run it. Cancel drops the ticket.",
      approve: "Allow",
      reject: "Cancel ticket",
    };
  }
  return {
    title: item.summary,
    body: "Continue lets the ticket go on. Cancel drops it.",
    approve: "Continue",
    reject: "Cancel ticket",
  };
}

interface Banner {
  tone: Tone;
  text: string;
}

/** The single most useful thing to tell the user right now. */
function describeBanner(
  state: SuperStateResponse | null,
  workerModelLabel: string,
  hasCheck: boolean,
  runnable: number,
  decisions: number,
): Banner | null {
  if (!state) {
    return null;
  }
  const dispatch = state.dispatch;
  const running = (state.summary.dispatched ?? 0) + (state.summary.verifying ?? 0);
  if (dispatch?.running) {
    const model = [dispatch.provider, dispatch.model].filter(Boolean).join(" / ");
    return {
      tone: "info",
      text: `Workers are running${model ? ` with ${model}` : ""}${
        running > 0 ? ` on ${plural(running, "ticket")}` : ""
      }. The board refreshes on its own.`,
    };
  }
  if (dispatch?.error) {
    return {
      tone: "danger",
      text: `The last run stopped: ${dispatch.error}`,
    };
  }
  if (decisions > 0) {
    return {
      tone: "warn",
      text: `${plural(decisions, "ticket")} ${decisions === 1 ? "needs" : "need"} your answer.`,
    };
  }
  const ready = state.summary.ready_for_review;
  if (ready > 0) {
    return {
      tone: "success",
      text: `${plural(ready, "ticket")} ready for review. Open each diff, then integrate.`,
    };
  }
  if (runnable > 0) {
    return {
      tone: hasCheck ? "info" : "warn",
      text: `${plural(runnable, "ticket")} ready to run${
        workerModelLabel ? ` with ${workerModelLabel}` : ""
      }.${hasCheck ? "" : " No check is set, so changes will arrive unchecked."}`,
    };
  }
  return null;
}

export function SuperAgentPanel({
  open,
  connected,
  state,
  loading,
  workerModelLabel = "",
  onRefresh,
  onRouteInput,
  onDispatch,
  onCancelTicket,
  onAskAgent,
  onResolveInbox,
  onIntegrateReady,
  onReviewTicketDiff,
  onClose,
}: SuperAgentPanelProps) {
  const [promptInput, setPromptInput] = useState("");
  const [admissionMode, setAdmissionMode] = useState<SuperAdmissionMode>("guarded");
  const [heldInput, setHeldInput] = useState<{
    text: string;
    message: string;
  } | null>(null);
  const [verifyCommand, setVerifyCommand] = useState("");
  const [verifyTouched, setVerifyTouched] = useState(false);
  const lastRunVerify = state?.dispatch?.verify_command?.trim() ?? "";

  // Start from the command the last run used, so a reload keeps the check.
  useEffect(() => {
    if (!verifyTouched && lastRunVerify) {
      setVerifyCommand(lastRunVerify);
    }
  }, [verifyTouched, lastRunVerify]);

  if (!open) {
    return null;
  }

  const tickets = state?.tickets ?? [];
  const unresolvedInbox = (state?.inbox ?? []).filter((item) => !item.resolved);
  const decisions = unresolvedInbox.filter((item) => item.kind !== "review_bundle");
  const readyTickets = tickets.filter((t) => t.state === "ready_for_review");
  const checkedReady = readyTickets.filter((t) => !isUnchecked(t)).length;
  const runnableIds = new Set(
    state?.runnable_ids ?? tickets.filter((t) => t.state === "admitted").map((t) => t.ticket_id),
  );
  const ticketTitles = new Map(tickets.map((t) => [t.ticket_id, t.title]));
  const dispatchRunning = Boolean(state?.dispatch?.running);
  const busy = loading || dispatchRunning;
  const configuredVerify = state?.configured_verify_command?.trim() ?? "";
  const effectiveVerify = verifyCommand.trim() || configuredVerify;
  const banner = describeBanner(
    state,
    workerModelLabel,
    Boolean(effectiveVerify),
    runnableIds.size,
    decisions.length,
  );

  const lanes = LANES.map((lane) => ({
    ...lane,
    tickets: tickets.filter((t) => laneOf(t) === lane.id),
  })).filter((lane) => lane.tickets.length > 0);

  async function submit(text: string, allowQuestion: boolean): Promise<void> {
    setHeldInput(null);
    const result = await onRouteInput(text, admissionMode, allowQuestion);
    if (result && result.routed === false) {
      setHeldInput({
        text,
        message:
          result.message ??
          "This reads like a question. Ask the Agent panel instead, or create a ticket anyway.",
      });
    }
  }

  async function handleSubmit(ev: FormEvent<HTMLFormElement>): Promise<void> {
    ev.preventDefault();
    const cleaned = promptInput.trim();
    if (!cleaned || busy) {
      return;
    }
    setPromptInput("");
    await submit(cleaned, false);
  }

  function renderTicket(ticket: SuperTicket) {
    const look = stateLook(ticket, dispatchRunning, runnableIds.has(ticket.ticket_id));
    const ready = ticket.state === "ready_for_review";
    const canReview = Boolean(ticket.branch) || ready;
    const canCancel = Boolean(onCancelTicket) && CANCELLABLE_STATES.has(ticket.state);
    const canIntegrateOne = ready && isUnchecked(ticket);
    const details = [
      ticket.verification_summary && ticket.state !== "admitted" ? ticket.verification_summary : "",
      ticket.blocked_reason && !["cancelled", "failed"].includes(ticket.state)
        ? ticket.blocked_reason
        : "",
    ].filter(Boolean);
    return (
      <li key={ticket.ticket_id} className={`super-ticket tone-${look.tone}`}>
        <div className="super-ticket-head">
          <span className={`super-status tone-${look.tone}`}>
            {look.icon}
            {look.label}
          </span>
          <span className="super-tag">{ticket.kind}</span>
          {ticket.risk_level === "high" ? (
            <span className="super-tag tone-danger">high risk</span>
          ) : null}
        </div>
        <div className="super-ticket-title">{ticket.title}</div>
        <div className="super-ticket-hint">
          {ticketHint(ticket, runnableIds.has(ticket.ticket_id), dispatchRunning, ticketTitles)}
        </div>
        <div className="super-ticket-meta">
          <span>{formatScope(ticket.scope_globs)}</span>
          <span>Risk {ticket.risk_level}</span>
          {ticket.attempts > 0 ? <span>{plural(ticket.attempts, "attempt")}</span> : null}
          <span className="super-ticket-id">{ticket.ticket_id}</span>
        </div>
        {details.length > 0 ? (
          <details className="super-ticket-details">
            <summary>
              <ChevronRight size={12} className="super-chevron" />
              Details
            </summary>
            {details.map((line) => (
              <div key={line} className="super-ticket-detail-line">
                {line}
              </div>
            ))}
          </details>
        ) : null}
        {canReview || canCancel ? (
          <div className="super-ticket-actions">
            {canReview ? (
              <button
                type="button"
                className="super-btn"
                disabled={!connected || loading}
                aria-label={`Review ticket diff ${ticket.ticket_id}`}
                onClick={() => void onReviewTicketDiff(ticket)}
              >
                <FileDiff size={ICON_SIZE} />
                Review diff
              </button>
            ) : null}
            {canIntegrateOne ? (
              <button
                type="button"
                className="super-btn"
                disabled={!connected || busy}
                aria-label={`Integrate ticket ${ticket.ticket_id}`}
                title="Merge this change after you reviewed it. No check ran on it."
                onClick={() => void onIntegrateReady([ticket.ticket_id])}
              >
                <GitMerge size={ICON_SIZE} />
                Integrate
              </button>
            ) : null}
            {canCancel && onCancelTicket ? (
              <button
                type="button"
                className="super-btn super-btn-quiet"
                disabled={!connected || busy}
                aria-label={`Cancel ticket ${ticket.ticket_id}`}
                onClick={() => void onCancelTicket(ticket)}
              >
                Cancel
              </button>
            ) : null}
          </div>
        ) : null}
      </li>
    );
  }

  return (
    <aside
      className="studio-super-slot super-panel"
      aria-label="Super-Agent Ticket Board and Inbox"
    >
      <header className="super-header">
        <Workflow size={16} className="super-header-icon" />
        <span className="super-header-title">Super-Agent</span>
        {decisions.length > 0 ? (
          <span className="super-count tone-warn" title="Tickets waiting for your answer">
            {decisions.length} need you
          </span>
        ) : null}
        <span className="super-header-spacer" />
        <button
          type="button"
          className="super-icon-btn"
          aria-label="Refresh board"
          title="Refresh board"
          disabled={!connected || loading}
          onClick={() => void onRefresh()}
        >
          <RefreshCw size={ICON_SIZE} />
        </button>
        <button
          type="button"
          className="super-icon-btn"
          aria-label="Close Super-Agent"
          title="Close"
          onClick={onClose}
        >
          <X size={ICON_SIZE} />
        </button>
      </header>

      <div className="super-scroll">
        <form className="super-section super-composer" onSubmit={(ev) => void handleSubmit(ev)}>
          <label htmlFor="super-goal-input" className="super-section-title">
            New goal
          </label>
          {tickets.length === 0 ? (
            <p className="super-muted">
              Give a goal with several parts. Each part becomes a ticket that a worker builds in its
              own worktree. For a question, use the Agent panel.
            </p>
          ) : null}
          <textarea
            id="super-goal-input"
            aria-label="Super-Agent project input"
            rows={tickets.length === 0 ? 3 : 2}
            className="super-input super-textarea"
            placeholder={"1. Add a /health endpoint in app.py\n2. Add tests for it"}
            value={promptInput}
            disabled={!connected || busy}
            onChange={(ev) => setPromptInput(ev.target.value)}
          />
          <div className="super-composer-row">
            <label htmlFor="super-admission-select" className="sr-only">
              Super-Agent admission mode
            </label>
            <select
              id="super-admission-select"
              className="super-input super-select"
              value={admissionMode}
              disabled={!connected || busy}
              aria-describedby="super-admission-hint"
              onChange={(ev) => setAdmissionMode(ev.target.value as SuperAdmissionMode)}
            >
              <option value="guarded">Guarded</option>
              <option value="strict">Strict</option>
              <option value="auto">Auto</option>
            </select>
            <button
              type="submit"
              className="super-btn super-btn-primary"
              disabled={!connected || busy || !promptInput.trim()}
            >
              Plan tickets
            </button>
          </div>
          <div id="super-admission-hint" className="super-muted">
            {ADMISSION_HINTS[admissionMode]}
          </div>
        </form>

        {heldInput ? (
          <div className="super-banner tone-warn" role="status">
            <div>{heldInput.message}</div>
            <div className="super-ticket-actions">
              {onAskAgent ? (
                <button
                  type="button"
                  className="super-btn super-btn-primary"
                  onClick={() => {
                    onAskAgent(heldInput.text);
                    setHeldInput(null);
                  }}
                >
                  Ask the Agent
                </button>
              ) : null}
              <button
                type="button"
                className="super-btn"
                disabled={!connected || busy}
                onClick={() => void submit(heldInput.text, true)}
              >
                Create ticket anyway
              </button>
            </div>
          </div>
        ) : null}

        {onDispatch ? (
          <section className="super-section" aria-labelledby="super-verify-label">
            <label
              id="super-verify-label"
              htmlFor="super-verify-input"
              className="super-section-title"
            >
              Check each change
            </label>
            <input
              id="super-verify-input"
              aria-label="Verify command"
              className="super-input super-mono"
              placeholder={configuredVerify || "Command, for example pytest -q"}
              value={verifyCommand}
              disabled={!connected || busy}
              spellCheck={false}
              onChange={(ev) => {
                setVerifyTouched(true);
                setVerifyCommand(ev.target.value);
              }}
            />
            {verifyCommand.trim() ? (
              <div className="super-verify-status tone-success">
                <ShieldCheck size={ICON_SIZE} />
                <span>
                  Each change runs <code>{verifyCommand.trim()}</code> in a sandbox. Only passing
                  changes count as checked.
                </span>
              </div>
            ) : configuredVerify ? (
              <div className="super-verify-status tone-success">
                <ShieldCheck size={ICON_SIZE} />
                <span>
                  Using <code>{configuredVerify}</code> from agent-forge.toml.
                </span>
              </div>
            ) : (
              <div className="super-verify-status tone-warn" role="note">
                <ShieldAlert size={ICON_SIZE} />
                <span>
                  Not set. Changes arrive unchecked and you review each one yourself.
                  <button
                    type="button"
                    className="super-link-btn"
                    disabled={!connected || busy}
                    onClick={() => {
                      setVerifyTouched(true);
                      setVerifyCommand(SUGGESTED_VERIFY_COMMAND);
                    }}
                  >
                    Use {SUGGESTED_VERIFY_COMMAND}
                  </button>
                </span>
              </div>
            )}
          </section>
        ) : null}

        <div className="super-actionbar">
          {onDispatch ? (
            <button
              type="button"
              className="super-btn super-btn-primary"
              disabled={!connected || busy || runnableIds.size === 0}
              onClick={() => void onDispatch(verifyCommand.trim())}
            >
              {dispatchRunning ? (
                <>
                  <Loader2 size={ICON_SIZE} className="super-spin" />
                  Running…
                </>
              ) : (
                <>
                  <Play size={ICON_SIZE} />
                  Run tickets ({runnableIds.size})
                </>
              )}
            </button>
          ) : null}
          <button
            type="button"
            className="super-btn"
            disabled={!connected || busy || checkedReady === 0}
            title="Merge every ticket whose check passed"
            onClick={() => void onIntegrateReady()}
          >
            <GitMerge size={ICON_SIZE} />
            Integrate checked ({checkedReady})
          </button>
        </div>

        {banner ? (
          <div className={`super-banner tone-${banner.tone}`} role="status" aria-label="Next step">
            {banner.text}
          </div>
        ) : null}

        {state && tickets.length > 0 ? <ProgressStrip tickets={tickets} /> : null}

        {decisions.length > 0 ? (
          <section className="super-section super-attention" aria-label="Attention Inbox">
            <div className="super-section-title">Waiting for your answer</div>
            <ul className="super-list">
              {decisions.map((item) => {
                const title = item.ticket_ids.map((id) => ticketTitles.get(id) ?? "").join(", ");
                const copy = inboxCopy(item, title);
                return (
                  <li key={item.item_id} className="super-ask">
                    <div className="super-ask-title">
                      <AlertTriangle size={ICON_SIZE} />
                      {copy.title}
                    </div>
                    {item.detail ? <div className="super-ask-detail">{item.detail}</div> : null}
                    <div className="super-muted">{copy.body}</div>
                    <div className="super-ticket-actions">
                      <button
                        type="button"
                        className="super-btn super-btn-primary"
                        disabled={!connected || busy}
                        aria-label={`${copy.approve} ${item.item_id}`}
                        onClick={() => void onResolveInbox(item.item_id, "approve")}
                      >
                        {copy.approve}
                      </button>
                      <button
                        type="button"
                        className="super-btn super-btn-danger"
                        disabled={!connected || busy}
                        aria-label={`${copy.reject} ${item.item_id}`}
                        onClick={() => void onResolveInbox(item.item_id, "reject")}
                      >
                        {copy.reject}
                      </button>
                    </div>
                  </li>
                );
              })}
            </ul>
          </section>
        ) : null}

        <section className="super-section super-board" aria-label="Ticket Board">
          <div className="super-section-title">Tickets ({tickets.length})</div>
          {tickets.length === 0 ? (
            <div className="super-empty">
              <CheckCircle2 size={18} />
              <span>No tickets yet. Plan a goal above to create some.</span>
            </div>
          ) : (
            lanes.map((lane) => (
              <details key={lane.id} className="super-lane" open={!lane.collapsed}>
                <summary className="super-lane-title">
                  <ChevronRight size={12} className="super-chevron" />
                  {lane.title}
                  <span className="super-lane-count">{lane.tickets.length}</span>
                </summary>
                <ul className="super-list">{lane.tickets.map(renderTicket)}</ul>
              </details>
            ))
          )}
        </section>
      </div>
    </aside>
  );
}

const STRIP_SEGMENTS: { id: LaneId; label: string; tone: Tone }[] = [
  { id: "done", label: "Merged", tone: "success" },
  { id: "review", label: "Ready", tone: "success" },
  { id: "active", label: "Running", tone: "info" },
  { id: "attention", label: "Needs you", tone: "warn" },
  { id: "queued", label: "Queued", tone: "neutral" },
  { id: "stopped", label: "Stopped", tone: "muted" },
];

/** A stacked bar of where every ticket is, readable at a glance. */
function ProgressStrip({ tickets }: { tickets: SuperTicket[] }) {
  const counts = STRIP_SEGMENTS.map((seg) => ({
    ...seg,
    count: tickets.filter((t) => laneOf(t) === seg.id).length,
  })).filter((seg) => seg.count > 0);
  return (
    <div className="super-strip" aria-label="Ticket summary">
      <div className="super-strip-bar" aria-hidden="true">
        {counts.map((seg) => (
          <span
            key={seg.id}
            className={`super-strip-seg tone-${seg.tone}`}
            style={{ flexGrow: seg.count }}
          />
        ))}
      </div>
      <div className="super-strip-legend">
        {counts.map((seg) => (
          <span key={seg.id} className="super-strip-item">
            <span className={`super-dot tone-${seg.tone}`} />
            {seg.label} {seg.count}
          </span>
        ))}
      </div>
    </div>
  );
}
