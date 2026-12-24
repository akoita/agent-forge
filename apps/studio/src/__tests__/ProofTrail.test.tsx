import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ProofTrail } from "../components/ProofTrail";
import type { TimelineEntry } from "../hooks/useAcpSession";
import type { TurnReceipt } from "../types/acp";
import { turnMarks } from "../utils/turns";

const base: TurnReceipt = {
  runId: "r",
  files: [],
  commands: [],
  verification: null,
  tokens: { prompt: 0, completion: 0, total: 0 },
  costUsd: 0,
  durationSeconds: 1,
  toolCalls: 0,
  state: "completed",
  protectedChanges: [],
  planChecks: [],
};
const edited = { files: [{ path: "a.py", added: 1, removed: 0, edits: 1 }] };
const check = (passed: boolean) => ({ command: "make test", passed, exitCode: passed ? 0 : 1, reason: "" });

const user = (id: string, text: string): TimelineEntry => ({ kind: "user", id, text });
const receipt = (id: string, patch: Partial<TurnReceipt>): TimelineEntry => ({
  kind: "receipt",
  id,
  receipt: { ...base, ...patch },
});

const timeline: TimelineEntry[] = [
  user("u1", "explain this"),
  receipt("r1", {}),
  user("u2", "fix the bug"),
  receipt("r2", { ...edited, verification: check(true) }),
  user("u3", "rename it"),
  receipt("r3", edited),
  user("u4", "add a test"),
  receipt("r4", { ...edited, verification: check(false) }),
  user("u5", "try again"),
];

describe("proof trail", () => {
  it("marks each turn by what it proved", () => {
    const proofs = (running: boolean, waiting = false) =>
      turnMarks(timeline, { running, waiting }).map((mark) => mark.proof);
    expect(proofs(false)).toEqual(["talk", "verified", "unchecked", "failed", "talk"]);
    expect(proofs(true).at(-1)).toBe("running");
    expect(proofs(true, true).at(-1)).toBe("waiting");
  });

  it("marks a turn that ended in an error as failed, whatever its receipt says", () => {
    const error: TimelineEntry = {
      kind: "error",
      id: "e1",
      prompt: "",
      error: { code: "x", title: "Stopped", cause: "", actions: [] } as never,
    };
    const marks = turnMarks([user("u1", "go"), error, receipt("r1", { verification: check(true) })], {
      running: false,
      waiting: false,
    });
    expect(marks[0].proof).toBe("failed");
  });

  it("names each turn, previews it on hover and jumps to it", async () => {
    const pointer = userEvent.setup();
    const onJump = vi.fn();
    const { container } = render(
      <ProofTrail marks={turnMarks(timeline, { running: false, waiting: false })} current={5} onJump={onJump} />,
    );
    const mark = screen.getByRole("button", { name: "Turn 2, Verified: fix the bug" });
    await pointer.hover(mark);
    expect(container.querySelector(".proof-peek")).toHaveTextContent("1 file +1 −0 · verified");
    await pointer.click(mark);
    expect(onJump).toHaveBeenCalledWith(2);
    expect(screen.getByRole("button", { name: /^Turn 5/ })).toHaveAttribute("aria-current", "step");
  });
});
