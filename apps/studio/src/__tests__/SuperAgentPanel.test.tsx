import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { AgentPanelProps } from "../components/AgentPanel";
import { SuperAgentPanel, formatElapsed } from "../components/SuperAgentPanel";
import type { SuperThread, SuperThreadDetail } from "../types/workspace";

function thread(overrides: Partial<SuperThread> = {}): SuperThread {
  return {
    id: "tkt-aaaaaaaaaa",
    title: "Add health route",
    status: "running",
    state: "dispatched",
    kind: "implement",
    checked: false,
    unchecked: false,
    detail: "",
    current_step: "shell pytest -q",
    steps: 4,
    attempts: 1,
    branch: "",
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
    started_at: null,
    finished_at: null,
    queued_notes: 0,
    live: true,
    ...overrides,
  };
}

function chat(overrides: Partial<AgentPanelProps> = {}): AgentPanelProps {
  return {
    connected: true,
    connectionState: "connected",
    sessions: [],
    activeSessionId: "sess_sup",
    configOptions: [],
    availableCommands: [],
    planEntries: [],
    timeline: [],
    pendingPermission: null,
    promptRunning: false,
    agentError: "",
    onDismissError: vi.fn(),
    onSelectSession: vi.fn(),
    onNewSession: vi.fn(),
    onChangeConfig: vi.fn(),
    onSendPrompt: vi.fn(),
    onCancelTurn: vi.fn(),
    onRespondPermission: vi.fn(),
    onOpenLocation: vi.fn(),
    ...overrides,
  };
}

function renderPanel(props: Partial<Parameters<typeof SuperAgentPanel>[0]> = {}) {
  const handlers = {
    onSelectThread: vi.fn(),
    onMessageThread: vi.fn(),
    onApproveThread: vi.fn(),
    onCancelThread: vi.fn(),
    onIntegrateThread: vi.fn(),
    onReviewThreadDiff: vi.fn(),
    onSaveSettings: vi.fn(),
    onClose: vi.fn(),
  };
  render(
    <SuperAgentPanel
      chat={chat()}
      threads={[]}
      counts={{}}
      settings={null}
      selectedThreadId={null}
      threadDetail={null}
      busy={false}
      modelLabel="anthropic / claude-haiku-5-5"
      {...handlers}
      {...props}
    />,
  );
  return handlers;
}

describe("SuperAgentPanel", () => {
  it("is a normal chat with an empty threads list", async () => {
    const user = userEvent.setup();
    const sendPrompt = vi.fn();
    renderPanel({ chat: chat({ onSendPrompt: sendPrompt }) });
    expect(screen.getByRole("complementary", { name: "Super-Agent" })).toBeInTheDocument();
    expect(screen.getByText(/No threads yet/)).toBeInTheDocument();
    expect(screen.queryByText(/Plan tickets/)).not.toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: /prompt/i }), "Add a health route{Enter}");
    expect(sendPrompt).toHaveBeenCalledWith("Add a health route", [], []);
  });

  it("lists threads with live status, current step and counts", async () => {
    const user = userEvent.setup();
    const handlers = renderPanel({
      threads: [
        thread(),
        thread({
          id: "tkt-bbbbbbbbbb",
          title: "Write docs",
          status: "ready",
          unchecked: true,
          live: false,
          current_step: "",
          detail: "No check command",
        }),
        thread({ id: "tkt-cccccccccc", title: "Risky change", status: "needs_you", live: false }),
      ],
      counts: { running: 1, ready: 1, needs_you: 1 },
    });
    const list = screen.getByRole("region", { name: "Threads" });
    expect(within(list).getByText("shell pytest -q")).toBeInTheDocument();
    expect(within(list).getByText("Working")).toBeInTheDocument();
    expect(within(list).getByText("Ready, unchecked")).toBeInTheDocument();
    expect(within(list).getAllByText(/needs you/i).length).toBeGreaterThan(0);
    expect(within(list).getByText("1 working")).toBeInTheDocument();
    await user.click(screen.getByLabelText("Open thread Write docs"));
    expect(handlers.onSelectThread).toHaveBeenCalledWith("tkt-bbbbbbbbbb");
  });

  it("opens one thread with its steps, report, actions and a message box", async () => {
    const user = userEvent.setup();
    const summary = thread({
      status: "ready",
      live: false,
      checked: true,
      branch: "agent-forge/super/tkt-aaaaaaaaaa",
      detail: "Checks passed",
    });
    const detail: SuperThreadDetail = {
      ...summary,
      goal: "Add GET /health to app.py.",
      follow_ups: ["Return JSON."],
      pending_notes: [],
      verification_summary: "Checks passed",
      blocked_reason: "",
      activity: [
        { at: 1, kind: "state", text: "Worker started" },
        { at: 2, kind: "step", text: "write_file app.py" },
      ],
      conversation: [
        { role: "user", text: "Ticket: Add health route" },
        { role: "assistant", text: "Added **/health**." },
      ],
    };
    const handlers = renderPanel({
      threads: [summary],
      counts: { ready: 1 },
      selectedThreadId: summary.id,
      threadDetail: detail,
    });
    const view = screen.getByLabelText("Thread Add health route");
    expect(within(view).getByText("write_file app.py")).toBeInTheDocument();
    expect(within(view).getByText("Add GET /health to app.py.")).toBeInTheDocument();
    expect(within(view).getByText("Return JSON.")).toBeInTheDocument();
    expect(within(view).getByText("Worker's report")).toBeInTheDocument();
    // The chat's prompt box gives way to the thread's own message box.
    expect(screen.queryByRole("textbox", { name: /prompt/i })).not.toBeInTheDocument();

    await user.click(within(view).getByRole("button", { name: /Review diff/ }));
    expect(handlers.onReviewThreadDiff).toHaveBeenCalledWith(summary);
    await user.click(within(view).getByRole("button", { name: /Integrate/ }));
    expect(handlers.onIntegrateThread).toHaveBeenCalledWith(summary.id);
    expect(within(view).getByText(/runs again from a fresh copy/)).toBeInTheDocument();
    await user.type(within(view).getByLabelText("Message this thread"), "Also add a test{Enter}");
    expect(handlers.onMessageThread).toHaveBeenCalledWith(summary.id, "Also add a test");
    await user.click(within(view).getByRole("button", { name: /Chat/ }));
    expect(handlers.onSelectThread).toHaveBeenCalledWith(null);
  });

  it("lets the user approve a waiting thread and stop a running one", async () => {
    const user = userEvent.setup();
    const waiting = thread({ status: "needs_you", live: false, detail: "Needs approval" });
    const handlers = renderPanel({ threads: [waiting], selectedThreadId: waiting.id });
    await user.click(screen.getByRole("button", { name: /Let it run/ }));
    expect(handlers.onApproveThread).toHaveBeenCalledWith(waiting.id);
    expect(screen.getByText(/Sending approves it/)).toBeInTheDocument();
  });

  it("shows a Stop button for a running thread", async () => {
    const user = userEvent.setup();
    const running = thread();
    const handlers = renderPanel({ threads: [running], selectedThreadId: running.id });
    await user.click(screen.getByRole("button", { name: /Stop/ }));
    expect(handlers.onCancelThread).toHaveBeenCalledWith(running.id);
    expect(screen.getByText(/when its current attempt ends/)).toBeInTheDocument();
  });

  it("keeps the check command behind the settings button", async () => {
    const user = userEvent.setup();
    const handlers = renderPanel({
      settings: {
        verify_command: null,
        configured_verify_command: "",
        effective_verify_command: "",
        provider: "",
        model: "",
      },
    });
    expect(screen.queryByLabelText("Check each thread with")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Thread settings" }));
    expect(screen.getByText(/claude-haiku-5-5/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("Check each thread with"), "pytest -q");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(handlers.onSaveSettings).toHaveBeenCalledWith("pytest -q");
  });

  it("formats elapsed time", () => {
    expect(formatElapsed(null, null, 100)).toBe("");
    expect(formatElapsed(100, 145, 0)).toBe("45s");
    expect(formatElapsed(0, null, 185)).toBe("");
    expect(formatElapsed(10, null, 200)).toBe("3m");
    expect(formatElapsed(1, 3_901, 0)).toBe("1h 5m");
  });
});
