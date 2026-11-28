import { useState, type FormEvent } from "react";
import type { SuperStateResponse, SuperTicket } from "../types/workspace";

interface SuperAgentPanelProps {
  open: boolean;
  connected: boolean;
  state: SuperStateResponse | null;
  loading: boolean;
  onRefresh: () => Promise<void> | void;
  onRouteInput: (
    rawText: string,
    admissionMode: "guarded" | "strict" | "auto",
  ) => Promise<void> | void;
  onResolveInbox: (itemId: string, decision: "approve" | "reject") => Promise<void> | void;
  onIntegrateReady: () => Promise<void> | void;
  onReviewTicketDiff: (ticket: SuperTicket) => Promise<void> | void;
  onClose: () => void;
}

export function SuperAgentPanel({
  open,
  connected,
  state,
  loading,
  onRefresh,
  onRouteInput,
  onResolveInbox,
  onIntegrateReady,
  onReviewTicketDiff,
  onClose,
}: SuperAgentPanelProps) {
  const [promptInput, setPromptInput] = useState("");
  const [admissionMode, setAdmissionMode] = useState<"guarded" | "strict" | "auto">("guarded");

  if (!open) {
    return null;
  }

  const tickets = state?.tickets ?? [];
  const unresolvedInbox = (state?.inbox ?? []).filter((item) => !item.resolved);
  const readyCount = state?.summary.ready_for_review ?? 0;

  async function handleSubmit(ev: FormEvent<HTMLFormElement>): Promise<void> {
    ev.preventDefault();
    const cleaned = promptInput.trim();
    if (!cleaned || loading) {
      return;
    }
    setPromptInput("");
    await onRouteInput(cleaned, admissionMode);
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
        <button
          type="button"
          className="btn-primary"
          disabled={!connected || loading || readyCount === 0}
          onClick={() => void onIntegrateReady()}
        >
          Integrate Verified ({readyCount})
        </button>
      </div>

      <form className="memory-add-form" onSubmit={(ev) => void handleSubmit(ev)}>
        <label htmlFor="super-admission-select" className="sr-only">
          Super-Agent admission mode
        </label>
        <select
          id="super-admission-select"
          className="agent-select"
          value={admissionMode}
          disabled={!connected || loading}
          onChange={(ev) =>
            setAdmissionMode(ev.target.value as "guarded" | "strict" | "auto")
          }
        >
          <option value="guarded">Admission: guarded</option>
          <option value="strict">Admission: strict</option>
          <option value="auto">Admission: auto</option>
        </select>

        <label htmlFor="super-goal-input" className="sr-only">
          Super-Agent project input
        </label>
        <textarea
          id="super-goal-input"
          rows={2}
          className="agent-composer-input"
          placeholder="Route multi-part project goal into DAG tickets..."
          value={promptInput}
          disabled={!connected || loading}
          onChange={(ev) => setPromptInput(ev.target.value)}
        />
        <button
          type="submit"
          className="btn-primary"
          disabled={!connected || loading || !promptInput.trim()}
        >
          Route Input
        </button>
      </form>

      <div className="memory-list">
        <div className="tool-section-label">Attention Inbox</div>
        {unresolvedInbox.length === 0 ? (
          <div className="empty-hint">No unresolved Inbox escalations.</div>
        ) : (
          unresolvedInbox.map((item) => (
            <div key={item.item_id} className="super-card super-inbox-card">
              <div className="memory-card-top">
                <span className="tool-feature-badge">{item.kind}</span>
                <span className="memory-card-id">{item.item_id}</span>
              </div>
              <div className="memory-card-text">{item.summary}</div>
              {item.detail ? <div className="super-detail">{item.detail}</div> : null}
              <div className="super-inbox-actions">
                <button
                  type="button"
                  className="btn-primary"
                  disabled={!connected || loading}
                  aria-label={`Approve ${item.item_id}`}
                  onClick={() => void onResolveInbox(item.item_id, "approve")}
                >
                  Approve
                </button>
                <button
                  type="button"
                  className="btn-danger"
                  disabled={!connected || loading}
                  aria-label={`Reject ${item.item_id}`}
                  onClick={() => void onResolveInbox(item.item_id, "reject")}
                >
                  Reject
                </button>
              </div>
            </div>
          ))
        )}

        <div className="tool-section-label">Ticket Board ({tickets.length})</div>
        {state ? (
          <div className="super-summary-row">
            <span>Admitted: {state.summary.admitted}</span>
            <span>Ready: {state.summary.ready_for_review}</span>
            <span>Integrated: {state.summary.integrated}</span>
            <span>Blocked: {state.summary.blocked}</span>
          </div>
        ) : null}
        {tickets.length === 0 ? (
          <div className="empty-hint">No tickets in ledger yet.</div>
        ) : (
          tickets.map((ticket) => {
            const canReview = Boolean(ticket.branch) || ticket.state === "ready_for_review";
            return (
              <div key={ticket.ticket_id} className="super-card">
                <div className="memory-card-top">
                  <span className={`super-state-pill state-${ticket.state}`}>{ticket.state}</span>
                  <span className="tool-kind-pill">{ticket.kind}</span>
                  <span className="memory-card-id">{ticket.ticket_id}</span>
                </div>
                <div className="super-ticket-title">{ticket.title}</div>
                <div className="super-ticket-meta">
                  Scope: {ticket.scope_globs.join(", ") || "**"} | Risk: {ticket.risk_level}
                  {ticket.depends_on.length > 0 ? ` | Deps: ${ticket.depends_on.length}` : ""}
                </div>
                {ticket.verification_summary ? (
                  <div className="super-detail">{ticket.verification_summary}</div>
                ) : null}
                {ticket.blocked_reason ? (
                  <div className="super-blocked">{ticket.blocked_reason}</div>
                ) : null}
                {canReview ? (
                  <div className="super-inbox-actions">
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={!connected || loading}
                      aria-label={`Review ticket diff ${ticket.ticket_id}`}
                      onClick={() => void onReviewTicketDiff(ticket)}
                    >
                      Review Ticket Diff
                    </button>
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
