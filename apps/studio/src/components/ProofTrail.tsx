import { Check, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { receiptSummary } from "../utils/receipt";
import { PROOF_LABELS, type TurnMark, type TurnProof } from "../utils/turns";

interface ProofTrailProps {
  marks: TurnMark[];
  /** The turn being read, highlighted on the trail. */
  current: number | null;
  onJump: (turn: number) => void;
}

/** Each state has its own shape, so the trail reads without colour. */
function Mark({ proof }: { proof: TurnProof }) {
  return (
    <span className={`proof-mark is-${proof}`} aria-hidden="true">
      {proof === "verified" ? <Check size={10} strokeWidth={3} /> : null}
      {proof === "failed" ? <X size={10} strokeWidth={3} /> : null}
      {proof === "waiting" ? "!" : null}
    </span>
  );
}

/**
 * The conversation at a glance: one mark per turn, saying what that turn
 * proved. Pointing at a mark shows the prompt and its receipt; a click goes
 * to the turn.
 */
export function ProofTrail({ marks, current, onJump }: ProofTrailProps) {
  const rootRef = useRef<HTMLElement>(null);
  const [peek, setPeek] = useState<{ turn: number; top: number } | null>(null);

  // A long trail scrolls: keep the turn being read in sight.
  useEffect(() => {
    const el = rootRef.current?.querySelector<HTMLElement>('[aria-current="step"]');
    el?.scrollIntoView?.({ block: "nearest" });
  }, [current]);

  const show = (turn: number, el: HTMLElement): void => {
    const box = rootRef.current?.getBoundingClientRect();
    const rect = el.getBoundingClientRect();
    if (box) setPeek({ turn, top: rect.top + rect.height / 2 - box.top });
  };
  const hide = (): void => setPeek(null);
  const peeked = peek ? marks.find((mark) => mark.turn === peek.turn) : undefined;

  return (
    <nav className="proof-trail" aria-label="Proof trail" ref={rootRef} onMouseLeave={hide}>
      <ol className="proof-trail-list" onScroll={hide}>
        {marks.map((mark) => (
          <li key={mark.turn}>
            <button
              type="button"
              className={`proof-step${mark.turn === current ? " is-current" : ""}`}
              aria-label={`Turn ${mark.turn}, ${PROOF_LABELS[mark.proof]}: ${shorten(mark.prompt)}`}
              aria-current={mark.turn === current ? "step" : undefined}
              onMouseEnter={(ev) => show(mark.turn, ev.currentTarget)}
              onFocus={(ev) => show(mark.turn, ev.currentTarget)}
              onBlur={hide}
              onClick={() => onJump(mark.turn)}
            >
              <Mark proof={mark.proof} />
            </button>
          </li>
        ))}
      </ol>
      {peek && peeked ? (
        <div className="proof-peek" style={{ top: peek.top }} aria-hidden="true">
          <div className="proof-peek-head">
            <span>Turn {peeked.turn}</span>
            <span className={`proof-peek-state is-${peeked.proof}`}>{PROOF_LABELS[peeked.proof]}</span>
          </div>
          <div className="proof-peek-prompt">{peeked.prompt || "Image only"}</div>
          {peeked.receipt ? <div className="proof-peek-receipt">{receiptSummary(peeked.receipt)}</div> : null}
        </div>
      ) : null}
    </nav>
  );
}

function shorten(prompt: string): string {
  const line = prompt.trim().replace(/\s+/g, " ");
  return line.length > 80 ? `${line.slice(0, 79)}…` : line || "Image only";
}
