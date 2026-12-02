import { useState, type ReactNode } from "react";
import type { TurnReceipt } from "../types/acp";
import { receiptMarkdown, receiptSummary } from "../utils/receipt";
import { formatDuration } from "../utils/toolSummary";

interface TurnReceiptCardProps {
  receipt: TurnReceipt;
  onOpenLocation: (path: string, line: number | null) => void;
  /** A rewind control for this turn, when the bridge keeps checkpoints. */
  rewind?: ReactNode;
}

/**
 * The end of a turn: files changed with line counts, commands run, the
 * verification result, cost and time. Copies as Markdown for a PR.
 */
export function TurnReceiptCard({ receipt, onOpenLocation, rewind }: TurnReceiptCardProps) {
  const [copied, setCopied] = useState(false);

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
    <section className="turn-receipt" aria-label="Turn receipt">
      <div className="turn-receipt-header">
        <span className="turn-receipt-title">Turn receipt</span>
        <span className="turn-receipt-summary">{receiptSummary(receipt)}</span>
        <button type="button" className="btn-secondary" onClick={() => void copy()}>
          {copied ? "Copied" : "Copy as Markdown"}
        </button>
        {rewind}
      </div>

      {receipt.protectedChanges.length ? (
        <div className="turn-receipt-protected" role="alert">
          <strong>Check before you commit or open this folder in an editor.</strong> This turn changed files
          that git or your editor can run on your machine:
          <ul>
            {receipt.protectedChanges.map((path) => (
              <li key={path}>
                <code>{path}</code>
              </li>
            ))}
          </ul>
          {rewind ? "Rewind this turn to undo them." : null}
        </div>
      ) : null}

      {receipt.files.length ? (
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

      {verification ? (
        <div className={`turn-receipt-verify ${verification.passed ? "passed" : "failed"}`}>
          Verify <code>{verification.command || "verify"}</code>: {verification.passed ? "passed" : "failed"}
          {verification.reason && !verification.passed ? ` (${verification.reason})` : ""}
        </div>
      ) : null}
    </section>
  );
}
