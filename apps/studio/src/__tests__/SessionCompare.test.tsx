import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ChangesPane } from "../components/ChangesPane";
import { SessionCompare, pairTurns } from "../components/SessionCompare";
import type { SessionTurnReceipt, TurnReceipt } from "../types/acp";

function receipt(overrides: Partial<TurnReceipt> = {}): TurnReceipt {
  return {
    runId: "r",
    files: [{ path: "app.py", added: 12, removed: 3, edits: 1 }],
    commands: [{ command: "pytest -q", exitCode: 0, durationMs: 900 }],
    verification: { command: "pytest -q", passed: true, exitCode: 0, reason: "" },
    tokens: { prompt: 100, completion: 50, total: 150 },
    costUsd: 0.0042,
    durationSeconds: 38,
    toolCalls: 4,
    state: "completed",
    protectedChanges: [],
    planChecks: [],
    ...overrides,
  };
}

const turn = (n: number, prompt: string, r: TurnReceipt | null = receipt()): SessionTurnReceipt => ({
  turn: n,
  prompt,
  receipt: r,
});

describe("pairTurns", () => {
  it("pairs shared prompts, newest first, ignoring case and spacing", () => {
    const pairs = pairTurns(
      [turn(1, "Add tests"), turn(2, "Add  /health")],
      [turn(1, "add /health"), turn(2, "Other")],
    );
    expect(pairs).toHaveLength(1);
    expect(pairs[0].left?.turn).toBe(2);
    expect(pairs[0].right?.turn).toBe(1);
  });

  it("falls back to each session's latest turn", () => {
    const pairs = pairTurns([turn(1, "a"), turn(2, "b")], [turn(1, "c")]);
    expect(pairs).toEqual([{ prompt: "", left: turn(2, "b"), right: turn(1, "c") }]);
    expect(pairTurns([], [])).toEqual([]);
  });
});

describe("SessionCompare", () => {
  it("shows both receipts for the same prompt side by side", async () => {
    const load = vi.fn(async (id: string) =>
      id === "a"
        ? [turn(1, "Add /health")]
        : [turn(1, "Add /health", receipt({ verification: { command: "pytest -q", passed: false, exitCode: 1, reason: "" }, costUsd: 0.01 }))],
    );
    const onOpen = vi.fn();
    render(
      <SessionCompare
        left={{ sessionId: "a", title: "Haiku try", branch: "agent-forge/session/a" }}
        right={{ sessionId: "b", title: "Sonnet try" }}
        load={load}
        onOpen={onOpen}
        onClose={vi.fn()}
      />,
    );
    const table = await screen.findByRole("table");
    expect(within(table).getByText("Add /health")).toBeInTheDocument();
    const check = within(table).getByRole("row", { name: /^Check/ });
    expect(within(check).getByText(/Passed/)).toBeInTheDocument();
    expect(within(check).getByText(/Failed/)).toBeInTheDocument();
    expect(within(table).getByRole("row", { name: /^Cost/ })).toHaveTextContent("$0.0042$0.0100");
    await userEvent.setup().click(within(table).getAllByRole("button", { name: "Open" })[1]);
    expect(onOpen).toHaveBeenCalledWith("b");
  });

  it("explains when neither session has a turn", async () => {
    render(
      <SessionCompare
        left={{ sessionId: "a", title: "A" }}
        right={{ sessionId: "b", title: "B" }}
        load={async () => []}
        onClose={vi.fn()}
      />,
    );
    expect(await screen.findByText(/Neither session has a turn yet/)).toBeInTheDocument();
  });
});

describe("ChangesPane for a worktree session", () => {
  it("offers to merge the branch and says why a merge waited", async () => {
    const onMerge = vi.fn();
    render(
      <ChangesPane
        files={[]}
        turns={[]}
        loading={false}
        busy={false}
        focusPath={null}
        onReview={vi.fn()}
        onOpenFile={vi.fn()}
        onClose={vi.fn()}
        onSetStaged={vi.fn()}
        worktree={{
          branch: "agent-forge/session/s1",
          merging: false,
          onMerge,
          blocked: { detail: "Your uncommitted changes to app.py overlap this change. Commit them first.", files: ["app.py"] },
        }}
      />,
    );
    expect(screen.getByText("agent-forge/session/s1")).toBeInTheDocument();
    expect(screen.queryByRole("radiogroup", { name: "Where the agent writes" })).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("overlap this change");
    await userEvent.setup().click(screen.getByRole("button", { name: "Merge into your branch" }));
    expect(onMerge).toHaveBeenCalled();
  });
});
