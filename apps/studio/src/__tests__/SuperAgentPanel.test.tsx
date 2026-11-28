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
    await user.click(screen.getByRole("button", { name: "Route Input" }));
    expect(onRouteInput).toHaveBeenCalledWith("Build module B", "guarded");

    await user.click(screen.getByLabelText("Approve ibx-1"));
    expect(onResolveInbox).toHaveBeenCalledWith("ibx-1", "approve");

    await user.click(screen.getByRole("button", { name: "Integrate Verified (1)" }));
    expect(onIntegrateReady).toHaveBeenCalledTimes(1);

    await user.click(screen.getByLabelText("Review ticket diff tkt-ready"));
    expect(onReviewTicketDiff).toHaveBeenCalledWith(SAMPLE_STATE.tickets[0]);
  });
});
