import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { SuperAgentPanel } from "../components/SuperAgentPanel";
import type { SuperStateResponse } from "../types/workspace";

const SAMPLE_STATE: SuperStateResponse = {
  ledger_dir: "/tmp/repo/.agent-forge/super-agent",
  tickets: [
    {
      ticket_id: "tkt-ready",
      parent_input_id: "inp-1",
      title: "Add health endpoint",
      goal: "Update app.py",
      kind: "implement",
      state: "ready_for_review",
      depends_on: [],
      scope_globs: ["app.py"],
      risk_level: "low",
      branch: "agent-forge/super/tkt-ready",
      verification_summary: "pytest passed",
      blocked_reason: "",
      attempts: 1,
      created_at: "2026-11-27T00:00:00Z",
      updated_at: "2026-11-27T00:00:00Z",
    },
    {
      ticket_id: "tkt-blocked",
      parent_input_id: "inp-1",
      title: "Deploy release",
      goal: "Run git push",
      kind: "implement",
      state: "blocked_on_human",
      depends_on: [],
      scope_globs: ["**"],
      risk_level: "high",
      branch: "",
      verification_summary: "",
      blocked_reason: "External operation requires human approval",
      attempts: 0,
      created_at: "2026-11-27T00:00:00Z",
      updated_at: "2026-11-27T00:00:00Z",
    },
  ],
  inbox: [
    {
      item_id: "ibx-1",
      kind: "approval",
      ticket_ids: ["tkt-blocked"],
      summary: "Deploy release requires approval",
      detail: "External git push requested",
      options: ["approve", "reject"],
      resolved: false,
      resolution: "",
      created_at: "2026-11-27T00:00:00Z",
    },
  ],
  summary: {
    total: 2,
    admitted: 0,
    dispatched: 0,
    ready_for_review: 1,
    integrated: 0,
    blocked: 1,
    failed: 0,
    unresolved_inbox: 1,
  },
};

describe("SuperAgentPanel", () => {
  it("routes inputs, resolves inbox items, integrates verified tickets, and reviews ticket diffs", async () => {
    const user = userEvent.setup();
    const onRefresh = vi.fn();
    const onRouteInput = vi.fn();
    const onResolveInbox = vi.fn();
    const onIntegrateReady = vi.fn();
    const onReviewTicketDiff = vi.fn();
    const onClose = vi.fn();

    render(
      <SuperAgentPanel
        open
        connected
        state={SAMPLE_STATE}
        loading={false}
        onRefresh={onRefresh}
        onRouteInput={onRouteInput}
        onResolveInbox={onResolveInbox}
        onIntegrateReady={onIntegrateReady}
        onReviewTicketDiff={onReviewTicketDiff}
        onClose={onClose}
      />,
    );

    expect(screen.getByText("Inbox: 1")).toBeInTheDocument();
    expect(screen.getByText("Add health endpoint")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Super-Agent project input"), "Build module B");
    await user.click(screen.getByRole("button", { name: "Plan Tickets" }));
    expect(onRouteInput).toHaveBeenCalledWith("Build module B", "guarded", false);

    await user.click(screen.getByLabelText("Approve ibx-1"));
    expect(onResolveInbox).toHaveBeenCalledWith("ibx-1", "approve");

    await user.click(screen.getByRole("button", { name: "Integrate Verified (1)" }));
    expect(onIntegrateReady).toHaveBeenCalledTimes(1);

    await user.click(screen.getByLabelText("Review ticket diff tkt-ready"));
    expect(onReviewTicketDiff).toHaveBeenCalledWith(SAMPLE_STATE.tickets[0]);
  });

  it("explains admitted tickets and runs or cancels them", async () => {
    const user = userEvent.setup();
    const onDispatch = vi.fn();
    const onCancelTicket = vi.fn();
    const admittedTicket = {
      ...SAMPLE_STATE.tickets[1],
      ticket_id: "tkt-admitted",
      title: "what insight?",
      state: "admitted",
      risk_level: "medium",
      blocked_reason: "",
    };
    const state: SuperStateResponse = {
      ...SAMPLE_STATE,
      tickets: [admittedTicket],
      inbox: [],
      summary: {
        ...SAMPLE_STATE.summary,
        admitted: 1,
        ready_for_review: 0,
        blocked: 0,
        unresolved_inbox: 0,
      },
      dispatch: { running: false },
    };

    render(
      <SuperAgentPanel
        open
        connected
        state={state}
        loading={false}
        workerModelLabel="anthropic / claude-haiku-5-5"
        onRefresh={vi.fn()}
        onRouteInput={vi.fn()}
        onDispatch={onDispatch}
        onCancelTicket={onCancelTicket}
        onResolveInbox={vi.fn()}
        onIntegrateReady={vi.fn()}
        onReviewTicketDiff={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    expect(
      screen.getByText(
        /1 ticket ready to run\. Choose Run tickets to start workers with anthropic \/ claude-haiku-5-5/,
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(/Set a verify command/)).toBeInTheDocument();
    expect(screen.getByText("Scope: whole repository | Risk: medium")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Verify command"), "pytest -q");
    expect(screen.queryByText(/Set a verify command/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Run tickets (1)" }));
    expect(onDispatch).toHaveBeenCalledWith("pytest -q");

    await user.click(screen.getByLabelText("Cancel ticket tkt-admitted"));
    expect(onCancelTicket).toHaveBeenCalledWith(admittedTicket);
  });

  it("explains tickets that wait on a dependency", () => {
    const base = {
      ...SAMPLE_STATE.tickets[1],
      state: "admitted",
      blocked_reason: "",
    };
    const first = { ...base, ticket_id: "tkt-a", title: "Add subtract" };
    const second = {
      ...base,
      ticket_id: "tkt-b",
      title: "Test subtract",
      depends_on: ["tkt-a"],
    };
    const state: SuperStateResponse = {
      ...SAMPLE_STATE,
      tickets: [first, second],
      inbox: [],
      runnable_ids: ["tkt-a"],
      summary: {
        ...SAMPLE_STATE.summary,
        admitted: 2,
        ready_for_review: 0,
        blocked: 0,
        unresolved_inbox: 0,
      },
    };
    render(
      <SuperAgentPanel
        open
        connected
        state={state}
        loading={false}
        onRefresh={vi.fn()}
        onRouteInput={vi.fn()}
        onDispatch={vi.fn()}
        onResolveInbox={vi.fn()}
        onIntegrateReady={vi.fn()}
        onReviewTicketDiff={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "Run tickets (1)" })).toBeEnabled();
    expect(screen.getByText("Waits for Add subtract to be integrated.")).toBeInTheDocument();
    expect(
      screen.getByText("1 ticket waits for the tickets it depends on to be integrated."),
    ).toBeInTheDocument();
  });

  it("shows running workers and disables new input while they run", () => {
    const state: SuperStateResponse = {
      ...SAMPLE_STATE,
      summary: { ...SAMPLE_STATE.summary, dispatched: 1 },
      dispatch: {
        running: true,
        provider: "anthropic",
        model: "claude-haiku-5-5",
      },
    };
    render(
      <SuperAgentPanel
        open
        connected
        state={state}
        loading={false}
        onRefresh={vi.fn()}
        onRouteInput={vi.fn()}
        onDispatch={vi.fn()}
        onResolveInbox={vi.fn()}
        onIntegrateReady={vi.fn()}
        onReviewTicketDiff={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(
      screen.getByText(/Workers are running with anthropic \/ claude-haiku-5-5 on 1 ticket/),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Running…" })).toBeDisabled();
    expect(screen.getByLabelText("Super-Agent project input")).toBeDisabled();
  });

  it("offers the Agent panel when the input reads as a question", async () => {
    const user = userEvent.setup();
    const onAskAgent = vi.fn();
    const onRouteInput = vi
      .fn()
      .mockResolvedValueOnce({
        ...SAMPLE_STATE,
        routed: false,
        suggestion: "agent",
        message: "This reads like a question, not a goal to split into tickets.",
      })
      .mockResolvedValueOnce({ ...SAMPLE_STATE, routed: true });

    render(
      <SuperAgentPanel
        open
        connected
        state={SAMPLE_STATE}
        loading={false}
        onRefresh={vi.fn()}
        onRouteInput={onRouteInput}
        onAskAgent={onAskAgent}
        onResolveInbox={vi.fn()}
        onIntegrateReady={vi.fn()}
        onReviewTicketDiff={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    await user.type(screen.getByLabelText("Super-Agent project input"), "what insight?");
    await user.click(screen.getByRole("button", { name: "Plan Tickets" }));
    expect(
      await screen.findByText("This reads like a question, not a goal to split into tickets."),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Create ticket anyway" }));
    expect(onRouteInput).toHaveBeenLastCalledWith("what insight?", "guarded", true);

    await user.type(screen.getByLabelText("Super-Agent project input"), "what insight?");
    onRouteInput.mockResolvedValueOnce({
      ...SAMPLE_STATE,
      routed: false,
      suggestion: "agent",
    });
    await user.click(screen.getByRole("button", { name: "Plan Tickets" }));
    await user.click(await screen.findByRole("button", { name: "Ask the Agent" }));
    expect(onAskAgent).toHaveBeenCalledWith("what insight?");
  });
});
