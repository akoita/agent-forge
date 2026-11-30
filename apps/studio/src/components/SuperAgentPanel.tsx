import { useState, type FormEvent } from "react";
import type { SuperAdmissionMode, SuperStateResponse, SuperTicket } from "../types/workspace";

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
  onIntegrateReady: () => Promise<void> | void;
  onReviewTicketDiff: (ticket: SuperTicket) => Promise<void> | void;
  onClose: () => void;
}

const ADMISSION_HINTS: Record<SuperAdmissionMode, string> = {
  guarded: "Guarded: high-risk tickets wait for your approval in the Inbox.",
  strict: "Strict: every ticket that changes code waits for your approval.",
  auto: "Auto: tickets run without approval unless a safety check stops them.",
};

const STATE_HINTS: Record<string, string> = {
  intake: "Being planned.",
  triaged: "Waiting for an admission decision.",
  admitted: "Admitted, not running yet. Choose Run tickets to start a worker.",
  dispatched: "A worker is making the change in an isolated worktree.",
  verifying: "Checking the worker's change.",
  ready_for_review: "Verified. Review the diff, then integrate it.",
  integrated: "Merged into your branch.",
  blocked_on_human: "Waiting for your decision in the Attention Inbox.",
  conflict: "Clashed with another change. Review it or cancel it.",
  failed: "Stopped. The reason is below.",
  cancelled: "Cancelled.",
};

const CANCELLABLE_STATES = new Set([
  "intake",
  "triaged",
  "admitted",
  "blocked_on_human",
  "ready_for_review",
  "conflict",
]);

function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

function formatScope(globs: string[]): string {
  const cleaned = globs.filter((glob) => glob.trim());
  if (cleaned.length === 0 || (cleaned.length === 1 && cleaned[0] === "**")) {
    return "whole repository";
  }
  return cleaned.join(", ");
}

interface NextStep {
  tone: "info" | "warn" | "error";
  text: string;
}

function describeNextSteps(
  state: SuperStateResponse | null,
  workerModelLabel: string,
  verifyCommand: string,
): NextStep[] {
  if (!state) {
    return [];
  }
  const { summary } = state;
  const dispatch = state.dispatch;
  const steps: NextStep[] = [];
  const running = (summary.dispatched ?? 0) + (summary.verifying ?? 0);

  if (dispatch?.running) {
    const model = [dispatch.provider, dispatch.model].filter(Boolean).join(" / ");
    steps.push({
      tone: "info",
      text: `Workers are running${model ? ` with ${model}` : ""}${
        running > 0 ? ` on ${plural(running, "ticket")}` : ""
      }. The board refreshes on its own.`,
    });
  } else if (dispatch?.error) {
    steps.push({
      tone: "error",
      text: `The last run stopped: ${dispatch.error}`,
    });
  }

  const runnable = state.runnable_ids?.length ?? summary.admitted;
  const waiting = summary.admitted - runnable;
  if (!dispatch?.running && runnable > 0) {
    steps.push({
      tone: "warn",
      text: `${plural(runnable, "ticket")} ready to run. Choose Run tickets to start workers${
        workerModelLabel ? ` with ${workerModelLabel}` : ""
      }.`,
    });
    if (!verifyCommand.trim()) {
      steps.push({
        tone: "warn",
        text: "Set a verify command, such as pytest -q, so finished tickets can be checked. Without one, every ticket stops in the Inbox.",
      });
    }
  }
  if (waiting > 0) {
    steps.push({
      tone: "info",
      text: `${plural(waiting, "ticket")} ${waiting === 1 ? "waits" : "wait"} for the tickets ${
        waiting === 1 ? "it depends" : "they depend"
      } on to be integrated.`,
    });
  }
  const decisions = state.inbox.filter((item) => !item.resolved && item.kind !== "review_bundle");
  if (decisions.length > 0) {
    steps.push({
      tone: "warn",
      text: `${plural(decisions.length, "Inbox item")} ${
        decisions.length === 1 ? "needs" : "need"
      } your decision. Approve lets the ticket run; Reject cancels it.`,
    });
  }
  if (summary.ready_for_review > 0) {
    steps.push({
      tone: "info",
      text: `${plural(summary.ready_for_review, "ticket")} passed verification. Review each diff, then choose Integrate Verified.`,
    });
  }
  if (summary.failed > 0 && !dispatch?.running) {
    steps.push({
      tone: "error",
      text: `${plural(summary.failed, "ticket")} failed. Each card shows why.`,
    });
  }
  return steps;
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

  if (!open) {
    return null;
  }

  const tickets = state?.tickets ?? [];
  const unresolvedInbox = (state?.inbox ?? []).filter((item) => !item.resolved);
  const readyCount = state?.summary.ready_for_review ?? 0;
  const runnableIds = new Set(
    state?.runnable_ids ??
      (state?.tickets ?? []).filter((t) => t.state === "admitted").map((t) => t.ticket_id),
  );
  const ticketTitles = new Map((state?.tickets ?? []).map((t) => [t.ticket_id, t.title]));
  const dispatchRunning = Boolean(state?.dispatch?.running);
  const busy = loading || dispatchRunning;
  const nextSteps = describeNextSteps(state, workerModelLabel, verifyCommand);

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

  return (
    <aside className="studio-super-slot" aria-label="Super-Agent Ticket Board and Inbox">
      <div className="agent-panel-header">
        <span>Super-Agent Orchestrator</span>
        <span className="tool-feature-badge">Inbox: {unresolvedInbox.length}</span>
        <button type="button" className="btn-secondary" onClick={onClose}>
          Close
        </button>
      </div>

      <div className="memory-toolbar">
        <button
          type="button"
          className="btn-secondary"
          disabled={!connected || loading}
          onClick={() => void onRefresh()}
        >
          Refresh Board
        </button>
        {onDispatch ? (
          <button
            type="button"
            className="btn-primary"
            disabled={!connected || busy || runnableIds.size === 0}
            onClick={() => void onDispatch(verifyCommand)}
          >
            {dispatchRunning ? "Running…" : `Run tickets (${runnableIds.size})`}
          </button>
        ) : null}
        <button
          type="button"
          className="btn-primary"
          disabled={!connected || busy || readyCount === 0}
          onClick={() => void onIntegrateReady()}
        >
          Integrate Verified ({readyCount})
        </button>
      </div>

      <form className="memory-add-form" onSubmit={(ev) => void handleSubmit(ev)}>
        <p className="super-intro">
          Give a goal with several parts. Super-Agent splits it into tickets, runs each in an
          isolated worker, verifies the change, and waits for you to integrate it. For a question,
          use the Agent panel.
        </p>
        <label htmlFor="super-admission-select" className="sr-only">
          Super-Agent admission mode
        </label>
        <select
          id="super-admission-select"
          className="agent-select"
          value={admissionMode}
          disabled={!connected || busy}
          aria-describedby="super-admission-hint"
          onChange={(ev) => setAdmissionMode(ev.target.value as SuperAdmissionMode)}
        >
          <option value="guarded">Admission: guarded</option>
          <option value="strict">Admission: strict</option>
          <option value="auto">Admission: auto</option>
        </select>
        <div id="super-admission-hint" className="super-detail">
          {ADMISSION_HINTS[admissionMode]}
        </div>

        <label htmlFor="super-goal-input" className="sr-only">
          Super-Agent project input
        </label>
        <textarea
          id="super-goal-input"
          rows={3}
          className="agent-composer-input"
          placeholder={"1. Add a /health endpoint in app.py\n2. Add tests for it"}
          value={promptInput}
          disabled={!connected || busy}
          onChange={(ev) => setPromptInput(ev.target.value)}
        />
        <button
          type="submit"
          className="btn-primary"
          disabled={!connected || busy || !promptInput.trim()}
        >
          Plan Tickets
        </button>
        {onDispatch ? (
          <>
            <label htmlFor="super-verify-input" className="super-field-label">
              Verify command
            </label>
            <input
              id="super-verify-input"
              className="agent-select"
              placeholder="pytest -q"
              value={verifyCommand}
              disabled={!connected || busy}
              onChange={(ev) => {
                setVerifyCommand(ev.target.value);
              }}
            />
            <div className="super-detail">
              Runs in a sandbox after each worker. A ticket is ready for review only when it passes.
            </div>
          </>
        ) : null}
      </form>

      {heldInput ? (
        <div className="super-callout tone-warn" role="status">
          <div>{heldInput.message}</div>
          <div className="super-inbox-actions">
            {onAskAgent ? (
              <button
                type="button"
                className="btn-primary"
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
              className="btn-secondary"
              disabled={!connected || busy}
              onClick={() => void submit(heldInput.text, true)}
            >
              Create ticket anyway
            </button>
          </div>
        </div>
      ) : null}

      {nextSteps.length > 0 ? (
        <div className="super-next-steps" aria-label="Next steps">
          <div className="tool-section-label">Next step</div>
          {nextSteps.map((step) => (
            <div key={step.text} className={`super-callout tone-${step.tone}`}>
              {step.text}
            </div>
          ))}
        </div>
      ) : null}

      <div className="memory-list">
        <div className="tool-section-label">Attention Inbox</div>
        {unresolvedInbox.length === 0 ? (
          <div className="empty-hint">Nothing needs your decision.</div>
        ) : (
          unresolvedInbox.map((item) => (
            <div key={item.item_id} className="super-card super-inbox-card">
              <div className="memory-card-top">
                <span className="tool-feature-badge">{item.kind}</span>
                <span className="memory-card-id">{item.item_id}</span>
              </div>
              <div className="memory-card-text">{item.summary}</div>
              {item.detail ? <div className="super-detail">{item.detail}</div> : null}
              {item.kind === "review_bundle" ? (
                <>
                  <div className="super-detail">
                    Review each diff below, then choose Integrate Verified. This note closes when
                    the tickets are integrated.
                  </div>
                  <div className="super-inbox-actions">
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={!connected || busy}
                      aria-label={`Dismiss ${item.item_id}`}
                      onClick={() => void onResolveInbox(item.item_id, "approve")}
                    >
                      Dismiss
                    </button>
                  </div>
                </>
              ) : (
                <div className="super-inbox-actions">
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={!connected || busy}
                    aria-label={`Approve ${item.item_id}`}
                    onClick={() => void onResolveInbox(item.item_id, "approve")}
                  >
                    Approve
                  </button>
                  <button
                    type="button"
                    className="btn-danger"
                    disabled={!connected || busy}
                    aria-label={`Reject ${item.item_id}`}
                    onClick={() => void onResolveInbox(item.item_id, "reject")}
                  >
                    Reject
                  </button>
                </div>
              )}
            </div>
          ))
        )}

        <div className="tool-section-label">Ticket Board ({tickets.length})</div>
        {state ? (
          <div className="super-summary-row">
            <span>Admitted: {state.summary.admitted}</span>
            <span>Running: {(state.summary.dispatched ?? 0) + (state.summary.verifying ?? 0)}</span>
            <span>Ready: {state.summary.ready_for_review}</span>
            <span>Integrated: {state.summary.integrated}</span>
            <span>Blocked: {state.summary.blocked}</span>
            {state.summary.failed > 0 ? <span>Failed: {state.summary.failed}</span> : null}
          </div>
        ) : null}
        {tickets.length === 0 ? (
          <div className="empty-hint">No tickets yet. Plan a goal above to create some.</div>
        ) : (
          tickets.map((ticket) => {
            const canReview = Boolean(ticket.branch) || ticket.state === "ready_for_review";
            const canCancel = Boolean(onCancelTicket) && CANCELLABLE_STATES.has(ticket.state);
            return (
              <div key={ticket.ticket_id} className="super-card">
                <div className="memory-card-top">
                  <span className={`super-state-pill state-${ticket.state}`}>
                    {ticket.state.replace(/_/g, " ")}
                  </span>
                  <span className="tool-kind-pill">{ticket.kind}</span>
                  <span className="memory-card-id">{ticket.ticket_id}</span>
                </div>
                <div className="super-ticket-title">{ticket.title}</div>
                <div className="super-state-hint">
                  {ticket.state === "admitted" && !runnableIds.has(ticket.ticket_id)
                    ? `Waits for ${ticket.depends_on
                        .map((dep) => ticketTitles.get(dep) ?? dep)
                        .join(", ")} to be integrated.`
                    : (STATE_HINTS[ticket.state] ?? "")}
                </div>
                <div className="super-ticket-meta">
                  Scope: {formatScope(ticket.scope_globs)} | Risk: {ticket.risk_level}
                  {ticket.depends_on.length > 0 ? ` | Deps: ${ticket.depends_on.length}` : ""}
                </div>
                {ticket.verification_summary ? (
                  <div className="super-detail">{ticket.verification_summary}</div>
                ) : null}
                {ticket.blocked_reason && ticket.state !== "cancelled" ? (
                  <div className="super-blocked">{ticket.blocked_reason}</div>
                ) : null}
                {canReview || canCancel ? (
                  <div className="super-inbox-actions">
                    {canReview ? (
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={!connected || loading}
                        aria-label={`Review ticket diff ${ticket.ticket_id}`}
                        onClick={() => void onReviewTicketDiff(ticket)}
                      >
                        Review Ticket Diff
                      </button>
                    ) : null}
                    {canCancel && onCancelTicket ? (
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={!connected || busy}
                        aria-label={`Cancel ticket ${ticket.ticket_id}`}
                        onClick={() => void onCancelTicket(ticket)}
                      >
                        Cancel
                      </button>
                    ) : null}
                  </div>
                ) : null}
              </div>
            );
          })
        )}
      </div>
    </aside>
  );
}
