import { CircleAlert, CircleCheck, CircleDot, X } from "lucide-react";
import { type ReactNode, useEffect, useMemo, useState } from "react";
import type { SessionTurnReceipt, TurnReceipt } from "../types/acp";

export interface CompareSide {
  sessionId: string;
  title: string;
  /** The session's worktree branch, if it has one. */
  branch?: string | null;
}

interface SessionCompareProps {
  left: CompareSide;
  right: CompareSide;
  load: (sessionId: string) => Promise<SessionTurnReceipt[]>;
  onClose: () => void;
  /** Open a session from its column. */
  onOpen?: (sessionId: string) => void;
}

export interface ComparedPrompt {
  prompt: string;
  left: SessionTurnReceipt | null;
  right: SessionTurnReceipt | null;
}

const normalize = (text: string) => text.trim().replace(/\s+/g, " ").toLowerCase();

/**
 * Pair the two sessions' turns by prompt, newest shared prompt first. When
 * no prompt is shared, the latest turn of each is compared.
 */
export function pairTurns(left: SessionTurnReceipt[], right: SessionTurnReceipt[]): ComparedPrompt[] {
  const rightByPrompt = new Map<string, SessionTurnReceipt>();
  for (const turn of right) rightByPrompt.set(normalize(turn.prompt), turn);
  const shared: ComparedPrompt[] = [];
  for (const turn of [...left].reverse()) {
    const match = rightByPrompt.get(normalize(turn.prompt));
    if (match && !shared.some((s) => normalize(s.prompt) === normalize(turn.prompt))) {
      shared.push({ prompt: turn.prompt, left: turn, right: match });
    }
  }
  if (shared.length > 0) return shared;
  const lastLeft = left[left.length - 1] ?? null;
  const lastRight = right[right.length - 1] ?? null;
  if (!lastLeft && !lastRight) return [];
  return [{ prompt: "", left: lastLeft, right: lastRight }];
}

function lines(receipt: TurnReceipt): { added: number; removed: number } {
  return receipt.files.reduce(
    (sum, f) => ({ added: sum.added + f.added, removed: sum.removed + f.removed }),
    { added: 0, removed: 0 },
  );
}

function Check({ receipt }: { receipt: TurnReceipt }) {
  const v = receipt.verification;
  if (!v) {
    return (
      <span className="compare-check">
        <CircleDot size={12} aria-hidden="true" /> Not checked
      </span>
    );
  }
  const Icon = v.passed ? CircleCheck : CircleAlert;
  return (
    <span className={`compare-check ${v.passed ? "is-passed" : "is-failed"}`}>
      <Icon size={12} aria-hidden="true" /> {v.passed ? "Passed" : "Failed"} <code>{v.command}</code>
    </span>
  );
}

const ROWS: { label: string; render: (r: TurnReceipt) => ReactNode }[] = [
  { label: "Check", render: (r) => <Check receipt={r} /> },
  {
    label: "Files changed",
    render: (r) =>
      r.files.length === 0 ? (
        "None"
      ) : (
        <ul className="compare-files">
          {r.files.map((f) => (
            <li key={f.path}>
              <code>{f.path}</code>{" "}
              <span className="compare-add">+{f.added}</span> <span className="compare-del">−{f.removed}</span>
            </li>
          ))}
        </ul>
      ),
  },
  {
    label: "Lines",
    render: (r) => {
      const { added, removed } = lines(r);
      return (
        <>
          <span className="compare-add">+{added}</span> <span className="compare-del">−{removed}</span>
        </>
      );
    },
  },
  { label: "Commands", render: (r) => `${r.commands.length} (${r.commands.filter((c) => c.exitCode !== 0).length} failed)` },
  { label: "Cost", render: (r) => `$${r.costUsd.toFixed(4)}` },
  { label: "Time", render: (r) => `${Math.round(r.durationSeconds)} s` },
  { label: "Tokens", render: (r) => r.tokens.total.toLocaleString() },
];

/** Two sessions' turn receipts side by side, for the same prompt. */
export function SessionCompare({ left, right, load, onClose, onOpen }: SessionCompareProps) {
  const [data, setData] = useState<{ left: SessionTurnReceipt[]; right: SessionTurnReceipt[] } | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let stale = false;
    setData(null);
    setError("");
    Promise.all([load(left.sessionId), load(right.sessionId)])
      .then(([l, r]) => {
        if (!stale) setData({ left: l, right: r });
      })
      .catch((err: unknown) => {
        if (!stale) setError(err instanceof Error ? err.message : "Could not load the receipts.");
      });
    return () => {
      stale = true;
    };
  }, [left.sessionId, right.sessionId, load]);

  const pairs = useMemo(() => (data ? pairTurns(data.left, data.right) : []), [data]);

  const head = (side: CompareSide) => (
    <th scope="col">
      <span className="compare-session-title">{side.title}</span>
      {side.branch ? <code className="compare-branch">{side.branch}</code> : null}
      {onOpen ? (
        <button type="button" className="btn-ghost compare-open" onClick={() => onOpen(side.sessionId)}>
          Open
        </button>
      ) : null}
    </th>
  );

  return (
    <section className="session-compare" aria-label="Compare sessions">
      <header className="changes-header">
        <div className="changes-title">
          <h2>Compare sessions</h2>
          <span className="changes-count">Turn receipts for the same prompt</span>
        </div>
        <button type="button" className="icon-button" aria-label="Close comparison" onClick={onClose}>
          <X size={16} aria-hidden="true" />
        </button>
      </header>
      <div className="compare-body">
        {error ? (
          <div className="changes-mode-confirm" role="alert">
            {error}
          </div>
        ) : !data ? (
          <div className="empty-hint">Loading receipts…</div>
        ) : pairs.length === 0 ? (
          <div className="empty-hint">Neither session has a turn yet. Send both the same prompt, then compare.</div>
        ) : (
          pairs.map((pair, idx) => (
            <table key={`${pair.prompt}-${idx}`} className="compare-table">
              <caption>
                {pair.prompt ? (
                  <>
                    Prompt: <q>{pair.prompt}</q>
                  </>
                ) : (
                  "No shared prompt: comparing each session's latest turn"
                )}
              </caption>
              <thead>
                <tr>
                  <td />
                  {head(left)}
                  {head(right)}
                </tr>
              </thead>
              <tbody>
                {ROWS.map((row) => (
                  <tr key={row.label}>
                    <th scope="row">{row.label}</th>
                    {[pair.left, pair.right].map((side, i) => (
                      <td key={i}>
                        {side?.receipt ? row.render(side.receipt) : side ? "No receipt kept" : "No turn"}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          ))
        )}
      </div>
    </section>
  );
}
