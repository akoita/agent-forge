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

    expect(screen.getByText("1 need you")).toBeInTheDocument();
    expect(screen.getByText("“Deploy release” needs your OK to run")).toBeInTheDocument();
    expect(screen.getByText("Add health endpoint")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Super-Agent project input"), "Build module B");
    await user.click(screen.getByRole("button", { name: "Plan tickets" }));
    expect(onRouteInput).toHaveBeenCalledWith("Build module B", "guarded", false);

    await user.click(screen.getByLabelText("Allow ibx-1"));
    expect(onResolveInbox).toHaveBeenCalledWith("ibx-1", "approve");

    await user.click(screen.getByRole("button", { name: "Integrate checked (1)" }));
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
        "1 ticket ready to run with anthropic / claude-haiku-5-5. No check is set, so changes will arrive unchecked.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(/Not set\. Changes arrive unchecked/)).toBeInTheDocument();
    expect(screen.getByText("Whole repository")).toBeInTheDocument();
    expect(screen.getByText("Risk medium")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Use pytest -q" }));
    expect(screen.getByLabelText("Verify command")).toHaveValue("pytest -q");
    expect(screen.queryByText(/Not set\. Changes arrive unchecked/)).not.toBeInTheDocument();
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
    await user.click(screen.getByRole("button", { name: "Plan tickets" }));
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
    await user.click(screen.getByRole("button", { name: "Plan tickets" }));
    await user.click(await screen.findByRole("button", { name: "Ask the Agent" }));
    expect(onAskAgent).toHaveBeenCalledWith("what insight?");
  });

  it("hands over an unchecked ticket for review and integrates it on request", async () => {
    const user = userEvent.setup();
    const onIntegrateReady = vi.fn();
    const unchecked = {
      ...SAMPLE_STATE.tickets[0],
      ticket_id: "tkt-unchecked",
      title: "add ORM to persist",
      verification_summary: "Not checked: no verify command is set.",
      metadata: { verification_reason: "unverified" },
    };
    const state: SuperStateResponse = {
      ...SAMPLE_STATE,
      tickets: [unchecked],
      inbox: [],
      summary: {
        ...SAMPLE_STATE.summary,
        blocked: 0,
        unresolved_inbox: 0,
        unverified: 1,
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
        onIntegrateReady={onIntegrateReady}
        onReviewTicketDiff={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(screen.getByText("Unchecked")).toBeInTheDocument();
    expect(
      screen.getByText("No check ran. Review the diff, then integrate it yourself."),
    ).toBeInTheDocument();
    // The bulk button only merges checked changes.
    expect(screen.getByRole("button", { name: "Integrate checked (0)" })).toBeDisabled();
    await user.click(screen.getByLabelText("Integrate ticket tkt-unchecked"));
    expect(onIntegrateReady).toHaveBeenCalledWith(["tkt-unchecked"]);
  });

  it("words a failed check as run again or cancel", async () => {
    const user = userEvent.setup();
    const onResolveInbox = vi.fn();
    const state: SuperStateResponse = {
      ...SAMPLE_STATE,
      inbox: [
        {
          ...SAMPLE_STATE.inbox[0],
          item_id: "ibx-check",
          summary: "Deploy release: verification failed",
          detail: "1 failed, 3 passed",
          options: ["retry", "cancel"],
        },
      ],
    };
    render(
      <SuperAgentPanel
        open
        connected
        state={state}
        loading={false}
        onRefresh={vi.fn()}
        onRouteInput={vi.fn()}
        onResolveInbox={onResolveInbox}
        onIntegrateReady={vi.fn()}
        onReviewTicketDiff={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(screen.getByText("The check failed on “Deploy release”")).toBeInTheDocument();
    await user.click(screen.getByLabelText("Run again ibx-check"));
    expect(onResolveInbox).toHaveBeenCalledWith("ibx-check", "approve");
    await user.click(screen.getByLabelText("Cancel ticket ibx-check"));
    expect(onResolveInbox).toHaveBeenLastCalledWith("ibx-check", "reject");
  });

  it("shows the configured verify command when the field is empty", () => {
    render(
      <SuperAgentPanel
        open
        connected
        state={{
          ...SAMPLE_STATE,
          configured_verify_command: "make test",
        }}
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
    expect(screen.getByText(/from agent-forge\.toml/)).toBeInTheDocument();
    expect(screen.getByLabelText("Verify command")).toHaveAttribute("placeholder", "make test");
  });

  it("starts the verify field from the command the last run used", () => {
    render(
      <SuperAgentPanel
        open
        connected
        state={{
          ...SAMPLE_STATE,
          dispatch: { running: false, verify_command: "pytest -q" },
        }}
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
    expect(screen.getByLabelText("Verify command")).toHaveValue("pytest -q");
  });
});
