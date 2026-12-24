import type { TimelineEntry } from "../hooks/useAcpSession";
import type { TurnReceipt } from "../types/acp";

/**
 * What a turn has to show for itself:
 * - `verified` / `failed`: its check passed, or the check or the turn itself failed.
 * - `unchecked`: it changed files and no check ran.
 * - `talk`: it changed nothing.
 * - `threads`: the Super-Agent started threads, which carry their own proof.
 * - `running` / `waiting`: still going, or stopped on your approval.
 */
export type TurnProof = "verified" | "failed" | "unchecked" | "talk" | "threads" | "running" | "waiting";

export const PROOF_LABELS: Record<TurnProof, string> = {
  verified: "Verified",
  failed: "Failed",
  unchecked: "Changed files, not checked",
  talk: "No file changes",
  threads: "Started threads",
  running: "Running",
  waiting: "Waiting for you",
};

export interface TurnMark {
  /** 1-based, as Rewind and Fork count turns. */
  turn: number;
  prompt: string;
  proof: TurnProof;
  receipt: TurnReceipt | null;
}

/** The Super-Agent's tools that hand work to threads. */
const STARTS_THREADS = new Set(["start_thread", "start_swarm"]);

/** One mark per turn of a conversation, for the proof trail. */
export function turnMarks(
  timeline: TimelineEntry[],
  { running, waiting }: { running: boolean; waiting: boolean },
): TurnMark[] {
  const marks: TurnMark[] = [];
  let supervised = false;
  for (const entry of timeline) {
    if (entry.kind === "user") {
      supervised = entry.role === "supervisor";
      marks.push({ turn: marks.length + 1, prompt: entry.text, proof: "talk", receipt: null });
      continue;
    }
    const mark = marks.at(-1);
    if (!mark) continue;
    if (entry.kind === "error") {
      mark.proof = "failed";
    } else if (supervised) {
      if (entry.kind === "tool" && STARTS_THREADS.has(entry.title) && mark.proof !== "failed") mark.proof = "threads";
    } else if (entry.kind === "receipt") {
      mark.receipt = entry.receipt;
      if (mark.proof !== "failed") mark.proof = receiptProof(entry.receipt);
    }
  }
  const last = marks.at(-1);
  if (last && running) last.proof = waiting ? "waiting" : "running";
  return marks;
}

function receiptProof(receipt: TurnReceipt): TurnProof {
  if (receipt.verification) return receipt.verification.passed ? "verified" : "failed";
  return receipt.files.length > 0 ? "unchecked" : "talk";
}
