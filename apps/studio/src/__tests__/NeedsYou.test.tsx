import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { NeedsYou, kindLook } from "../components/NeedsYou";
import type { InboxEntry, IssueReport } from "../types/workspace";

const failedCheck: InboxEntry = {
  item_id: "ibx-1",
  kind: "input_check",
  summary: "All 2 tickets merged, but the whole check failed on the merged result",
  detail: "FAILED tests/test_calc.py::test_total",
  options: ["approve", "reject"],
  created_at: "2026-12-11T19:00:00Z",
  tickets: [
    { id: "tkt-a", title: "Add subtract()", state: "integrated", thread: true },
    { id: "tkt-b", title: "Add multiply()", state: "integrated", thread: true },
  ],
};

const outsideApproval: InboxEntry = {
  item_id: "ibx-2",
  kind: "approval",
  summary: "Refactor auth: touches a protected path",
  detail: "",
  options: ["approve", "reject"],
  created_at: "2026-12-11T19:01:00Z",
  tickets: [{ id: "tkt-c", title: "Refactor auth", state: "blocked_on_human", thread: false }],
};

const report: IssueReport = {
  input_id: "inp-1",
  repo: "acme/app",
  number: 12,
  url: "https://github.com/acme/app/issues/12",
  title: "Add a helper (issue #12)",
  status: "Ready for review",
  body: "**Agent Forge: Ready for review**\n\n- Changed its own check: No existing test was changed.\n\n<!-- marker -->\n",
  digest: "d".repeat(64),
  updates: false,
  can_post: true,
};

describe("Needs you", () => {
  it("shows an issue's comment in full before it can be posted", async () => {
    const user = userEvent.setup();
    const onAnswerReport = vi.fn();
    render(
      <NeedsYou items={[]} reports={[report]} busy={false} onAnswer={vi.fn()} onOpenThread={vi.fn()} onAnswerReport={onAnswerReport} />,
    );
    expect(screen.getByRole("heading", { name: "Post the result on issue #12?" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Post on GitHub" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Read the comment" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("No existing test was changed.");
    expect(onAnswerReport).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Post on GitHub" }));
    expect(onAnswerReport).toHaveBeenCalledExactlyOnceWith(report, true);
    expect(screen.queryByRole("dialog")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Don't post" }));
    expect(onAnswerReport).toHaveBeenLastCalledWith(report, false);
  });

  it("keeps an invited person from posting from the owner's account", () => {
    const theirs = { ...report, can_post: false, updates: true };
    render(<NeedsYou items={[]} reports={[theirs]} busy={false} onAnswer={vi.fn()} onOpenThread={vi.fn()} onAnswerReport={vi.fn()} />);
    expect(screen.getByRole("heading", { name: "Update the result on issue #12?" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Read the comment" })).toBeDisabled();
  });

  it("shows nothing when the Super-Agent waits on nothing", () => {
    const { container } = render(<NeedsYou items={[]} busy={false} onAnswer={vi.fn()} onOpenThread={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("offers a fix thread for a failed whole check and opens its threads", async () => {
    const user = userEvent.setup();
    const onFix = vi.fn();
    const onOpenThread = vi.fn();
    const onAnswer = vi.fn();
    render(<NeedsYou items={[failedCheck]} busy={false} onAnswer={onAnswer} onFix={onFix} onOpenThread={onOpenThread} />);
    expect(screen.getByRole("heading", { name: "The merged result fails the whole check" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Fix in a thread" }));
    expect(onFix).toHaveBeenCalledWith("ibx-1");
    await user.click(screen.getByRole("button", { name: "Add multiply()" }));
    expect(onOpenThread).toHaveBeenCalledWith("tkt-b");
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(onAnswer).toHaveBeenCalledWith("ibx-1", "reject", "Dismissed");
  });

  it("names work started outside Studio and answers its approval", async () => {
    const user = userEvent.setup();
    const onAnswer = vi.fn();
    render(<NeedsYou items={[outsideApproval]} busy={false} onAnswer={onAnswer} onOpenThread={vi.fn()} />);
    expect(screen.getByText("started outside Studio")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Refactor auth" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Approve" }));
    expect(onAnswer).toHaveBeenCalledWith("ibx-2", "approve", "Approved");
  });

  it("disables the answers while an action runs", () => {
    render(<NeedsYou items={[outsideApproval]} busy onAnswer={vi.fn()} onOpenThread={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled();
  });

  it("asks to run a ticket again after its check failed", () => {
    const look = kindLook({ kind: "approval", options: ["retry", "cancel"] });
    expect(look.title).toBe("Its check failed: run it again?");
    expect(look.choices.map((c) => c.label)).toEqual(["Run again", "Cancel"]);
  });

  it("shows your own queue first once Studio knows who you are", async () => {
    const user = userEvent.setup();
    const yours: InboxEntry = { ...outsideApproval, item_id: "ibx-3", owners: ["akoita"], mine: true };
    const theirs: InboxEntry = {
      ...outsideApproval,
      item_id: "ibx-4",
      summary: "Migrate the users table",
      owners: ["dba-team"],
      mine: false,
    };
    render(<NeedsYou items={[yours, theirs]} busy={false} onAnswer={vi.fn()} onOpenThread={vi.fn()} />);
    expect(screen.getByText("for you")).toBeInTheDocument();
    expect(screen.queryByText("Migrate the users table")).toBeNull();
    expect(screen.getByRole("button", { name: "Yours (1)" })).toHaveAttribute("aria-pressed", "true");
    await user.click(screen.getByRole("button", { name: "Team (2)" }));
    expect(screen.getByText("Migrate the users table")).toBeInTheDocument();
    expect(screen.getByText("for dba-team")).toBeInTheDocument();
  });

  it("says when nothing is yours but others wait", () => {
    const theirs: InboxEntry = { ...outsideApproval, owners: ["dba-team"], mine: false };
    render(<NeedsYou items={[theirs]} busy={false} onAnswer={vi.fn()} onOpenThread={vi.fn()} />);
    expect(screen.getByText("Nothing waits on you. Others have 1 open.")).toBeInTheDocument();
  });

  it("lists everything, with no switch, when Studio does not know who you are", () => {
    render(<NeedsYou items={[{ ...outsideApproval, owners: [], mine: null }]} busy={false} onAnswer={vi.fn()} onOpenThread={vi.fn()} />);
    expect(screen.queryByRole("group", { name: "Whose decisions" })).toBeNull();
    expect(screen.getByRole("button", { name: "Approve" })).toBeInTheDocument();
  });

  it("assigns an item to people, or back to anyone", async () => {
    const user = userEvent.setup();
    const onAssign = vi.fn();
    const item: InboxEntry = { ...outsideApproval, owners: ["dba-team"], mine: false, assigned_by: "Ana" };
    render(<NeedsYou items={[item]} busy={false} onAnswer={vi.fn()} onAssign={onAssign} onOpenThread={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Team (1)" }));
    expect(screen.getByText("for dba-team")).toHaveAttribute("title", "Assigned by Ana");

    await user.click(screen.getByRole("button", { name: "Assign" }));
    const box = screen.getByRole("textbox", { name: "Who it is for" });
    expect(box).toHaveValue("dba-team");
    await user.clear(box);
    await user.type(box, "Ben,  Dee");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(onAssign).toHaveBeenCalledWith(item.item_id, ["Ben", "Dee"]);
  });

  it("keeps the answers off for someone whose role or limit does not cover the item", () => {
    const item: InboxEntry = { ...outsideApproval, owners: [], mine: true, can_answer: false };
    render(<NeedsYou items={[item]} busy={false} onAnswer={vi.fn()} onOpenThread={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Approve" })).toHaveAttribute(
      "title",
      "Your role or your limit does not let you answer this.",
    );
  });
});
