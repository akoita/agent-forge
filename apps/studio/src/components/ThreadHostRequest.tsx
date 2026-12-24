import { Globe, X, Check } from "lucide-react";
import type { ThreadHostRequest } from "../types/workspace";

const ICON = 14;

/**
 * A running thread asks to reach named hosts (ADR-055). Allowing adds only
 * these hosts to its sandbox until the run ends; nothing else opens.
 */
export function ThreadHostRequestCard({
  request,
  busy = false,
  onAnswer,
}: {
  request: ThreadHostRequest;
  busy?: boolean;
  onAnswer?: (allow: boolean, requestId: string) => void;
}) {
  const hosts = request.hosts.join(", ");
  return (
    <div className="thread-integration is-blocked thread-host-request" role="alert" aria-label="Network request">
      <Globe size={ICON} aria-hidden="true" />
      <div className="thread-integration-body">
        <p>
          <strong>Wants to reach {hosts}. </strong>
          {request.reason}
        </p>
        <p className="thread-host-request-note">
          Allowing lets this thread and the check of its work reach only{" "}
          {request.hosts.length === 1 ? "this host" : "these hosts"}, and only until this run ends. Other hosts stay blocked. If you do not answer in time, it is declined.
        </p>
        {onAnswer ? (
          <div className="thread-integration-actions">
            <button
              type="button"
              className="super-btn super-btn-primary"
              disabled={busy}
              onClick={() => onAnswer(true, request.id)}
            >
              <Check size={ICON} /> Allow for this run
            </button>
            <button type="button" className="super-btn" disabled={busy} onClick={() => onAnswer(false, request.id)}>
              <X size={ICON} /> Decline
            </button>
          </div>
        ) : null}
      </div>
    </div>
  );
}
