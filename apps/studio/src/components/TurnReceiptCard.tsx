import { ChevronRight, CircleAlert, CircleCheck, CircleDashed, CircleX, Receipt, ShieldCheck } from "lucide-react";
import { useId, useState } from "react";
import type { PlanCheckResult, TurnReceipt } from "../types/acp";

const PLAN_CHECK_LABEL: Record<PlanCheckResult, string> = { met: "Met", failed: "Not met", not_run: "Not run" };
import { COMMAND_FILES_NOTE, checkSandbox, receiptMarkdown, receiptSummary } from "../utils/receipt";
import { formatDuration } from "../utils/toolSummary";

interface TurnReceiptCardProps {
  receipt: TurnReceipt;
  onOpenLocation: (path: string, line: number | null) => void;
  /** The turn can be rewound from its prompt. */
  canRewind?: boolean;
}

/** Whether the turn left something to look at, so its receipt starts open. */
function needsReading(receipt: TurnReceipt): boolean {
  return (
    receipt.files.length > 0 ||
    receipt.verification?.passed === false ||
    receipt.protectedChanges.length > 0 ||
    Boolean(receipt.problems?.length) ||
    Boolean(receipt.modelFallback) ||
    Boolean(receipt.planChecks?.some((row) => row.result === "failed" || row.unproven))
  );
}

/**
 * The end of a turn: files changed with line counts, commands run, the
 * verification result, cost and time. One line until there is something to
 * read. Copies as Markdown for a PR.
 */
export function TurnReceiptCard({ receipt, onOpenLocation, canRewind = false }: TurnReceiptCardProps) {
  const [copied, setCopied] = useState(false);
  const [open, setOpen] = useState(() => needsReading(receipt));
  const bodyId = useId();

  const copy = async (): Promise<void> => {
    try {
      await navigator.clipboard.writeText(receiptMarkdown(receipt));
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  };

  const verification = receipt.verification;
  return (
    <section className={`turn-receipt${open ? "" : " is-collapsed"}`} aria-label="Turn receipt">
      <button
        type="button"
        className="turn-receipt-header"
        aria-expanded={open}
        aria-controls={open ? bodyId : undefined}
        title={open ? "Show one line" : "Show commands, checks and where they ran"}
        onClick={() => setOpen((was) => !was)}
      >
        {verification ? (
          verification.passed ? (
            <CircleCheck className="turn-receipt-icon is-passed" size={16} aria-hidden="true" />
          ) : (
            <CircleX className="turn-receipt-icon is-failed" size={16} aria-hidden="true" />
          )
        ) : (
          <Receipt className="turn-receipt-icon" size={16} aria-hidden="true" />
        )}
        <span className="turn-receipt-title">Turn receipt</span>
        <span className="turn-receipt-summary">{receiptSummary(receipt)}</span>
        <ChevronRight className={`turn-receipt-chevron${open ? " is-open" : ""}`} size={14} aria-hidden="true" />
      </button>

      {open ? (
        <div id={bodyId}>
          {receipt.protectedChanges.length ? (
            <div className="turn-receipt-protected" role="alert">
              <strong>Check before you commit or open this folder in an editor.</strong> This turn changed files that git or
              your editor can run on your machine:
              <ul>
                {receipt.protectedChanges.map((path) => (
                  <li key={path}>
                    <code>{path}</code>
                  </li>
                ))}
              </ul>
              {canRewind ? "Rewind this turn, from its prompt, to undo them." : null}
            </div>
          ) : null}

          {receipt.modelFallback ? (
            <div className="turn-receipt-problems" role="note" aria-label="Model switched">
              <div className="turn-receipt-label">
                <code>{receipt.modelFallback.from}</code> declined a request; this turn finished on{" "}
                <code>{receipt.modelFallback.to}</code>.
              </div>
            </div>
          ) : null}

          {receipt.problems?.length ? (
            <div className="turn-receipt-problems" role="note" aria-label="Problems reported">
              <div className="turn-receipt-label">The agent reported a problem</div>
              <ul>
                {receipt.problems.map((problem, idx) => (
                  <li key={`${idx}-${problem.kind}`}>
                    <CircleAlert size={12} aria-hidden="true" />
                    <span className="receipt-problem-kind">{problem.kind}</span>
                    <span>{problem.detail}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          <div className="turn-receipt-body">
            {receipt.files.length ? (
              <div className="turn-receipt-col">
                <div className="turn-receipt-label">Files changed</div>
                <ul className="turn-receipt-files" aria-label="Files changed">
                  {receipt.files.map((file) => (
                    <li key={file.path}>
                      <button type="button" className="receipt-file" onClick={() => onOpenLocation(file.path, null)}>
                        {file.path}
                      </button>
                      <span className="receipt-added">+{file.added}</span>
                      <span className="receipt-removed">−{file.removed}</span>
                    </li>
                  ))}
                </ul>
                {receipt.commands.length ? <div className="turn-receipt-label">{COMMAND_FILES_NOTE}</div> : null}
              </div>
            ) : null}

            {receipt.commands.length || verification ? (
              <div className="turn-receipt-col">
                <div className="turn-receipt-label">{verification ? "Verification" : "Commands run"}</div>
                {verification ? (
                  <div className={`turn-receipt-verify ${verification.passed ? "passed" : "failed"}`}>
                    <code>{verification.command || "verify"}</code>
                    <span className="turn-receipt-verify-result">{verification.passed ? "Passed" : "Failed"}</span>
                    {verification.reason && !verification.passed ? (
                      <span className="turn-receipt-verify-reason">{verification.reason}</span>
                    ) : null}
                    <span className="turn-receipt-verify-sandbox">{checkSandbox(verification.sandbox)}</span>
                  </div>
                ) : null}
                {receipt.commands.length ? (
                  <ul className="turn-receipt-commands" aria-label="Commands run">
                    {receipt.commands.map((cmd, idx) => (
                      <li key={`${idx}-${cmd.command}`} className={cmd.exitCode === 0 ? "" : "receipt-failed"}>
                        <code>$ {cmd.command}</code>
                        <span>
                          {cmd.exitCode === 0 ? "ok" : `exit ${cmd.exitCode}`} · {formatDuration(cmd.durationMs)}
                        </span>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>
            ) : null}
          </div>

          {receipt.planChecks?.length ? (
            <div className="turn-receipt-plan">
              <div className="turn-receipt-label">Plan checks</div>
              <ul aria-label="Plan checks">
                {receipt.planChecks.map((row) => (
                  <li key={row.id} className={`receipt-plan-row is-${row.result}`}>
                    {row.result === "met" ? (
                      <CircleCheck size={12} aria-hidden="true" />
                    ) : row.result === "failed" ? (
                      <CircleX size={12} aria-hidden="true" />
                    ) : (
                      <CircleDashed size={12} aria-hidden="true" />
                    )}
                    <span className="receipt-plan-title">{row.title}</span>
                    <code>{row.check}</code>
                    <span className="receipt-plan-result">{PLAN_CHECK_LABEL[row.result]}</span>
                    {row.unproven ? <span className="receipt-plan-unproven">Marked done without proof</span> : null}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {receipt.approvals?.length ? (
            <div className="turn-receipt-problems" role="note" aria-label="Approvals">
              <div className="turn-receipt-label">Approvals</div>
              <ul>
                {receipt.approvals.map((row, index) => (
                  <li key={index}>
                    {row.name || row.role} ({row.role}) {row.decision === "approved" ? "approved" : "refused"}{" "}
                    <code>{row.category}</code>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          <div className="turn-receipt-actions">
            {receipt.sandbox ? (
              <span className="turn-receipt-sandbox" title="Where this turn's commands ran">
                <ShieldCheck size={12} aria-hidden="true" /> {receipt.sandbox}
              </span>
            ) : null}
            <button type="button" className="btn-secondary" onClick={() => void copy()}>
              {copied ? "Copied" : "Copy as Markdown"}
            </button>
          </div>
        </div>
      ) : null}
    </section>
  );
}
