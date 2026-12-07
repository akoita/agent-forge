import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { PlanPanel, isUnproven, planProgress } from "../components/PlanPanel";
import type { PlanDocument, PlanStep } from "../types/acp";
import { parseReceipt, receiptMarkdown } from "../utils/receipt";

const step = (id: string, overrides: Partial<PlanStep> = {}): PlanStep => ({
  id,
  title: `Step ${id}`,
  check: `test ${id}`,
  status: "pending",
  comments: [],
  ...overrides,
});

const doc = (steps: PlanStep[], revision = 1, agentRevision = 1): PlanDocument => ({ steps, revision, agentRevision });

function setup(plan: PlanDocument | null, overrides: Partial<Parameters<typeof PlanPanel>[0]> = {}) {
  const props = {
    plan,
    planMode: false,
    running: false,
    onEdit: vi.fn(async () => true),
    onComment: vi.fn(async () => true),
    onRemoveComment: vi.fn(async () => true),
    onRun: vi.fn(),
    ...overrides,
  };
  render(<PlanPanel {...props} />);
  return props;
}

describe("PlanPanel", () => {
  it("renders nothing without a plan outside Plan mode, and explains Plan mode when empty", () => {
    const { container } = render(
      <PlanPanel plan={null} planMode={false} running={false} onEdit={vi.fn()} onComment={vi.fn()} onRemoveComment={vi.fn()} onRun={vi.fn()} />,
    );
    expect(container).toBeEmptyDOMElement();
    setup(doc([]), { planMode: true });
    expect(screen.getByText(/writes a plan here first, without changing files/)).toBeInTheDocument();
  });

  it("sends a comment with Ctrl+Enter and lets the user remove an unread one", async () => {
    const user = userEvent.setup();
    const props = setup(
      doc([step("s1", { comments: [{ id: "c1", text: "old", at: "", delivered: false }] }), step("s2")]),
    );
    await user.click(screen.getByRole("button", { name: "Comment on step 2" }));
    await user.type(screen.getByRole("textbox", { name: "Your comment on step 2" }), "Use pathlib{Control>}{Enter}{/Control}");
    expect(props.onComment).toHaveBeenCalledWith("s2", "Use pathlib");
    expect(screen.queryByRole("textbox", { name: "Your comment on step 2" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove comment" }));
    expect(props.onRemoveComment).toHaveBeenCalledWith("s1", "c1");
  });

  it("does not offer to remove a comment the agent has read", () => {
    setup(doc([step("s1", { comments: [{ id: "c1", text: "seen", at: "", delivered: true }] })]));
    expect(screen.getByText("Read by the agent")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove comment" })).not.toBeInTheDocument();
  });

  it("edits steps: reorder, delete, add, and drops empty new rows", async () => {
    const user = userEvent.setup();
    const props = setup(doc([step("s1"), step("s2"), step("s3")]));
    await user.click(screen.getByRole("button", { name: "Edit steps" }));
    await user.click(screen.getByRole("button", { name: "Move step 3 up" }));
    await user.click(screen.getByRole("button", { name: "Delete step 1" }));
    await user.click(screen.getByRole("button", { name: /Add step/ }));
    await user.click(screen.getByRole("button", { name: /Add step/ }));
    await user.type(screen.getByRole("textbox", { name: "Step 3 title" }), "Run the linter");
    await user.click(screen.getByRole("button", { name: "Save plan" }));
    expect(props.onEdit).toHaveBeenCalledWith([
      { id: "s3", title: "Step s3", check: "test s3" },
      { id: "s2", title: "Step s2", check: "test s2" },
      { title: "Run the linter", check: "" },
    ]);
  });

  it("disables editing while a turn runs but keeps comments open", () => {
    setup(doc([step("s1", { status: "in_progress" })]), { running: true });
    expect(screen.getByRole("button", { name: "Edit steps" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Comment on step 1" })).toBeEnabled();
  });

  it("shows unsent edits, check results and unproven steps, and runs the plan from Plan mode", async () => {
    const user = userEvent.setup();
    const props = setup(
      doc(
        [
          step("s1", { status: "completed", lastCheck: { result: "met", turn: 2, exitCode: 0 } }),
          step("s2", { status: "completed", lastCheck: { result: "failed", turn: 2, exitCode: 1 } }),
          step("s3"),
        ],
        3,
        2,
      ),
      { planMode: true },
    );
    expect(screen.getByText("2 of 3 done")).toBeInTheDocument();
    expect(screen.getByText("Your edits go with your next message")).toBeInTheDocument();
    expect(within(screen.getByRole("listitem", { name: "Step 1: Step s1" })).getByText("Check passed")).toBeInTheDocument();
    const second = screen.getByRole("listitem", { name: "Step 2: Step s2" });
    expect(within(second).getByText("Check failed")).toBeInTheDocument();
    expect(within(second).getByText(/Marked done, but its check has not passed/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Carry out the plan/ }));
    expect(props.onRun).toHaveBeenCalled();
  });

  it("collapses with a labelled toggle", async () => {
    const user = userEvent.setup();
    setup(doc([step("s1")]));
    await user.click(screen.getByRole("button", { name: "Hide the plan" }));
    expect(screen.queryByText("Step s1")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show the plan" })).toHaveAttribute("aria-expanded", "false");
  });
});

describe("plan helpers", () => {
  it("counts progress and flags unproven steps", () => {
    expect(planProgress(null)).toEqual({ done: 0, total: 0 });
    expect(planProgress(doc([step("a", { status: "completed" }), step("b")]))).toEqual({ done: 1, total: 2 });
    expect(isUnproven(step("a", { status: "completed" }))).toBe(true);
    expect(isUnproven(step("a", { status: "completed", check: "" }))).toBe(false);
    expect(isUnproven(step("a", { status: "completed", lastCheck: { result: "met", turn: 1, exitCode: 0 } }))).toBe(false);
  });

  it("reads plan checks from the receipt and copies them as Markdown", () => {
    const receipt = parseReceipt({
      runId: "r",
      agentForge: {
        receipt: {
          files: [],
          commands: [],
          tokens: {},
          plan: [
            { id: "s1", title: "Add helper", check: "pytest -q", status: "completed", result: "met", unproven: false },
            { id: "s2", title: "Docs", check: "make docs", status: "completed", result: "bogus", unproven: true },
          ],
        },
      },
    });
    expect(receipt?.planChecks.map((row) => row.result)).toEqual(["met", "not_run"]);
    const md = receiptMarkdown(receipt!);
    expect(md).toContain("## Plan checks");
    expect(md).toContain("- Docs: `make docs` not run (marked done without proof)");
  });
});
