import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { AgentPanelProps } from "../components/AgentPanel";
import { ChatPanel } from "../components/ChatPanel";
import { headline, summarizeSteps } from "../utils/toolSummary";
import {
  cardSubtitle,
  cardsAfterReply,
  formatElapsed,
  problemSummary,
  threadIdOf,
  ThreadsMenu,
  earlierSentence,
  updateSentence,
} from "../components/SuperAgentPanel";
import type { ToolCallEntry } from "../components/ToolCallCard";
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
    chat_id: "sess_sup",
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
    turnRole: "supervisor",
    onTurnRoleChange: vi.fn(),
    ...overrides,
  };
}

function renderPanel(props: Partial<Parameters<typeof ChatPanel>[0]> = {}) {
  const handlers = {
    onSelectThread: vi.fn(),
    onMessageThread: vi.fn(),
    onWithdrawMessage: vi.fn(),
    onApproveThread: vi.fn(),
    onAnswerHostRequest: vi.fn(),
    onCancelThread: vi.fn(),
    onIntegrateThread: vi.fn(),
    onOpenThreadPullRequest: vi.fn(),
    onApplyThread: vi.fn(),
    onResolveThread: vi.fn(),
    onApplyThreadWithMarkers: vi.fn(),
    onPull: vi.fn(),
    onUseEarlierResult: vi.fn(),
    onRecheckThread: vi.fn(),
    onReviewThreadDiff: vi.fn(),
    onSaveSettings: vi.fn(),
  };
  render(
    <ChatPanel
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

function renderWithTimeline(timeline: AgentPanelProps["timeline"], threads: SuperThread[]) {
  let handlers = renderPanel({ chat: chat({ timeline }), threads });
  return {
    rerender: (nextTimeline: AgentPanelProps["timeline"], nextThreads: SuperThread[]) => {
      cleanup();
      handlers = renderPanel({ chat: chat({ timeline: nextTimeline }), threads: nextThreads });
      return handlers;
    },
    handlers,
  };
}

describe("SuperAgentPanel", () => {
  it("keeps the conversation's own elements when a thread opens beside it", () => {
    // Rebuilding them would lose the scroll position and stop following new output.
    const one = thread();
    const props = {
      chat: chat(), threads: [one], counts: {}, settings: null, threadDetail: null, busy: false, modelLabel: "",
      onSelectThread: vi.fn(), onMessageThread: vi.fn(),
    };
    const { rerender } = render(<ChatPanel {...props} selectedThreadId={null} />);
    const box = screen.getByLabelText("Agent prompt");
    rerender(<ChatPanel {...props} selectedThreadId={one.id} />);
    expect(screen.getByLabelText(`Thread ${one.title}`)).toBeInTheDocument();
    expect(box).toBeInTheDocument();
  });

  it("goes back from an open thread to the chat", async () => {
    const user = userEvent.setup();
    const one = thread();
    const handlers = renderPanel({ threads: [one], selectedThreadId: one.id });
    await user.click(screen.getByTitle("Close the threads and go back to the chat"));
    expect(handlers.onSelectThread).toHaveBeenLastCalledWith(null);
  });

  it("words a started thread by its title, and counts it in the summary", () => {
    const entry = {
      kind: "tool", id: "t1", toolCallId: "c1", title: "start_thread", toolKind: "other", status: "completed",
      rawInput: { title: "Add search" }, content: [], locations: [],
    } as ToolCallEntry;
    expect(headline(entry)).toMatchObject({ verb: "Started a thread:", subject: "Add search" });
    expect(summarizeSteps([entry, { ...entry, id: "t2" }])).toMatch(/started 2 threads/i);
  });

  it("names the plan in plain words, not by its tool", () => {
    const entry = {
      kind: "tool", id: "t1", toolCallId: "c1", title: "update_plan", toolKind: "edit", status: "completed",
      rawInput: { steps: [] }, content: [], locations: [],
    } as ToolCallEntry;
    expect(headline(entry)).toMatchObject({ verb: "Wrote", subject: "the plan" });
    expect(summarizeSteps([entry])).toBe("Wrote the plan");
  });

  it("offers a chat without a project starters that need no project, and no git notice", () => {
    renderPanel({ scratch: true, folder: { git: false, remote: "", branch: "" }, onMakeGitRepository: vi.fn() });
    expect(screen.queryByText("Fix failing tests")).not.toBeInTheDocument();
    expect(screen.queryByText(/not a git repository/i)).not.toBeInTheDocument();
  });

  it("takes images in the chat prompt when the bridge accepts them (#634)", () => {
    renderPanel({ chat: chat({ imageInputSupported: true }) });
    expect(screen.getByTestId("agent-image-input")).toBeInTheDocument();
  });

  it("is a normal chat with an empty threads list", async () => {
    const user = userEvent.setup();
    const sendPrompt = vi.fn();
    renderPanel({ chat: chat({ onSendPrompt: sendPrompt }) });
    expect(screen.getByRole("complementary", { name: "Chat" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Threads" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Plan tickets/)).not.toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: /prompt/i }), "Add a health route{Enter}");
    expect(sendPrompt).toHaveBeenCalledWith("Add a health route", [], [], "supervisor");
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
    // The summary sits in the header; the list stays closed until opened.
    const toggle = screen.getByRole("button", { name: /^Threads/ });
    expect(screen.getByRole("complementary", { name: "Chat" }).querySelector(".agent-panel-header")).toContainElement(toggle);
    expect(screen.queryByRole("region", { name: "Threads" })).not.toBeInTheDocument();
    // What needs you comes first; the other counts are in the menu.
    expect(toggle).toHaveTextContent("1 needs you");
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const list = screen.getByRole("region", { name: "Threads" });
    expect(within(list).getByText("shell pytest -q")).toBeInTheDocument();
    expect(within(list).getByText("Working")).toBeInTheDocument();
    expect(within(list).getByText("Ready, unchecked")).toBeInTheDocument();
    expect(within(list).getAllByText(/needs you/i).length).toBeGreaterThan(0);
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
    // The thread opens beside the chat, so the Super-Agent's prompt box stays.
    expect(screen.getByRole("textbox", { name: /prompt/i })).toBeInTheDocument();
    expect(within(view).getByText(/To this thread only/)).toBeInTheDocument();

    await user.click(within(view).getByRole("button", { name: /Review diff/ }));
    expect(handlers.onReviewThreadDiff).toHaveBeenCalledWith(summary);
    await user.click(within(view).getByRole("button", { name: /More ways to bring in/ }));
    await user.click(screen.getByRole("menuitem", { name: /Merge with git/ }));
    expect(handlers.onIntegrateThread).toHaveBeenCalledWith(summary.id);
    await user.click(within(view).getByRole("button", { name: /Open PR/ }));
    expect(handlers.onOpenThreadPullRequest).toHaveBeenCalledWith(summary.id);
    expect(within(view).getByText(/runs again in this thread, from your current files/)).toBeInTheDocument();
    await user.type(within(view).getByLabelText("Message thread Add health route"), "Also add a test{Enter}");
    expect(handlers.onMessageThread).toHaveBeenCalledWith(summary.id, "Also add a test");
    // The tab names and closes the thread: the view repeats neither.
    expect(within(view).queryByRole("button", { name: /Close/ })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Close thread Add health route" }));
    expect(handlers.onSelectThread).toHaveBeenCalledWith(null);
  });

  it("shows why a thread's check failed, not only its exit code", () => {
    const summary = thread({ status: "needs_you", live: false, detail: "Verification failed after 2 attempt(s)" });
    const detail: SuperThreadDetail = {
      ...summary,
      goal: "Fix it.",
      follow_ups: [],
      pending_notes: [],
      verification_summary: "Independent check failed (exit 1): `mvn -q test`",
      check_output: "[ERROR] Tests run: 5, Failures: 1",
      blocked_reason: "",
      activity: [],
      conversation: [],
    };
    renderPanel({ threads: [summary], selectedThreadId: summary.id, threadDetail: detail });
    const view = screen.getByLabelText("Thread Add health route");
    expect(within(view).getByText("Check output")).toBeInTheDocument();
    expect(within(view).getByText("[ERROR] Tests run: 5, Failures: 1")).toBeInTheDocument();
  });

  it("lets the user take back a message the thread has not received", async () => {
    const user = userEvent.setup();
    const running = thread({ status: "running", live: true });
    const detail: SuperThreadDetail = {
      ...running,
      goal: "Fix it.",
      follow_ups: [],
      pending_notes: ["Use port 9000", "Run the check again"],
      verification_summary: "",
      blocked_reason: "",
      activity: [],
      conversation: [],
    };
    const handlers = renderPanel({ threads: [running], selectedThreadId: running.id, threadDetail: detail });
    await user.click(screen.getByRole("button", { name: "Remove waiting message: Run the check again" }));
    expect(handlers.onWithdrawMessage).toHaveBeenCalledWith(running.id, "Run the check again");
  });

  it("lets the user approve a waiting thread and stop a running one", async () => {
    const user = userEvent.setup();
    const waiting = thread({ status: "needs_you", live: false, detail: "Needs approval" });
    const handlers = renderPanel({ threads: [waiting], selectedThreadId: waiting.id });
    await user.click(screen.getByRole("button", { name: /Let it run/ }));
    expect(handlers.onApproveThread).toHaveBeenCalledWith(waiting.id);
    expect(screen.getByText(/Sending approves this thread/)).toBeInTheDocument();
  });

  it("shows how long the running command takes and what it prints", () => {
    const running = thread({
      status: "running",
      live: true,
      current_step: "run_shell scripts/check",
      step_progress: "Running for 2m 10s, stops by itself at 5m. 34.1 MB downloaded, still arriving.",
      step_output: "downloading toolchain",
    });
    renderPanel({ threads: [running], selectedThreadId: running.id });
    const view = screen.getByLabelText(`Thread ${running.title}`);
    expect(within(view).getByText(/34.1 MB downloaded, still arriving/)).toBeInTheDocument();
    expect(within(view).getByLabelText("Live output")).toHaveTextContent("downloading toolchain");
  });

  it("shows a thread's network request and passes the answer with its id", async () => {
    const user = userEvent.setup();
    const asking = thread({
      status: "needs_you",
      live: true,
      detail: "Asks to reach upload.wikimedia.org: Fetch the test image.",
      host_request: {
        id: "req123",
        hosts: ["upload.wikimedia.org"],
        reason: "Fetch the test image.",
        asked_at: 1,
        expires_at: 601,
      },
    });
    const handlers = renderPanel({ threads: [asking], selectedThreadId: asking.id });
    const card = screen.getByRole("alert", { name: "Network request" });
    expect(within(card).getByText(/Wants to reach upload.wikimedia.org/)).toBeInTheDocument();
    expect(within(card).getByText(/only until this run ends/)).toBeInTheDocument();
    // Its own answer replaces "Let it run", which would not apply to a running thread.
    expect(screen.queryByRole("button", { name: /Let it run/ })).toBeNull();
    await user.click(within(card).getByRole("button", { name: /Allow for this run/ }));
    expect(handlers.onAnswerHostRequest).toHaveBeenCalledWith(asking.id, true, "req123");
    await user.click(within(card).getByRole("button", { name: /Decline/ }));
    expect(handlers.onAnswerHostRequest).toHaveBeenCalledWith(asking.id, false, "req123");
  });

  it("says on the card what a running thread waits for, not Starting", () => {
    const detail = "Asks to reach repo.example.org: Download the test plugin.";
    const asking = thread({ status: "needs_you", live: true, current_step: "", detail });
    expect(cardSubtitle(asking)).toBe(detail);
    const starting = thread({ status: "running", live: true, current_step: "", detail: "" });
    expect(cardSubtitle(starting)).toBe("Starting");
    const working = thread({ status: "running", live: true, current_step: "Reading files" });
    expect(cardSubtitle(working)).toBe("Reading files");
  });

  it("marks a research thread as read-only and says it cannot run commands", () => {
    const research = thread({ kind: "research", title: "Check network" });
    renderPanel({ threads: [research], selectedThreadId: research.id });
    const view = screen.getByLabelText("Thread Check network");
    const kind = within(view).getByText("research, read-only");
    expect(kind).toHaveAttribute("title", expect.stringContaining("cannot run commands"));
  });

  it("explains a quota failure and retries it on another model", async () => {
    const user = userEvent.setup();
    const failed = thread({
      status: "failed",
      state: "failed",
      live: false,
      detail: "Gemini quota exhausted.",
      error: {
        code: "quota_exhausted",
        title: "The model's quota is used up",
        cause: "The provider refused the request because the quota for this key is used up.",
        actions: [
          { id: "switch_model", label: "Switch model" },
          { id: "retry", label: "Retry" },
        ],
      },
    });
    const onRetryThread = vi.fn();
    renderPanel({
      threads: [failed],
      selectedThreadId: failed.id,
      onRetryThread,
      chat: chat({
        configOptions: [
          {
            id: "model",
            name: "Model",
            type: "select",
            currentValue: "gemini-helium",
            options: [
              { value: "gemini-helium", name: "Gemini Helium" },
              { value: "claude-haiku-5-5", name: "Haiku" },
            ],
          },
        ],
      }),
    });
    const alert = screen.getByRole("alert");
    expect(within(alert).getByText("The model's quota is used up")).toBeInTheDocument();
    expect(screen.queryByText(/--model/)).not.toBeInTheDocument();
    expect(within(alert).getByRole("button", { name: /^Retry$/ })).toBeInTheDocument();
    await user.selectOptions(within(alert).getByLabelText("Model for the retry"), "claude-haiku-5-5");
    await user.click(within(alert).getByRole("button", { name: /Switch model and retry/ }));
    expect(onRetryThread).toHaveBeenCalledWith(failed.id, "claude-haiku-5-5", undefined);
  });

  it("offers to continue a thread that agent-forge's budget stopped, keeping its work", async () => {
    const user = userEvent.setup();
    const stopped = thread({
      status: "failed",
      state: "failed",
      live: false,
      branch: "agent-forge/super/tkt-aaaaaaaaaa-a1",
      detail: "Stopped at agent-forge's per-run limit (Token budget exceeded).",
      error: {
        code: "budget",
        title: "Stopped at agent-forge's token limit for one run",
        cause: "This is agent-forge's own per-run limit, not your provider account.",
        actions: [
          { id: "continue", label: "Continue with more budget" },
          { id: "retry", label: "Try again" },
        ],
      },
    });
    const onRetryThread = vi.fn();
    renderPanel({ threads: [stopped], selectedThreadId: stopped.id, onRetryThread });
    const alert = screen.getByRole("alert");
    expect(within(alert).getByText(/not your provider account/)).toBeInTheDocument();
    expect(screen.getByText(/Work so far is kept on/)).toBeInTheDocument();
    await user.click(within(alert).getByRole("button", { name: /Continue with more budget/ }));
    expect(onRetryThread).toHaveBeenLastCalledWith(stopped.id, undefined, false);
    await user.click(within(alert).getByRole("button", { name: /Start over/ }));
    expect(onRetryThread).toHaveBeenLastCalledWith(stopped.id, undefined, true);
  });

  it("lets a thread queued for budget run now, and shows what a thread used (#770)", async () => {
    const user = userEvent.setup();
    const queued = thread({
      status: "queued", live: false, waits_for_budget: true, current_step: "", tokens: 0, cost_usd: 0,
      detail: "Waits for a running thread to finish, then starts on its own. Let it run starts it now.",
    });
    const handlers = renderPanel({ threads: [queued], selectedThreadId: queued.id });
    expect(screen.queryByText(/tokens/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Let it run/ }));
    expect(handlers.onApproveThread).toHaveBeenCalledWith(queued.id);
    cleanup();

    const running = thread({ tokens: 12_400, cost_usd: 0.021 });
    renderPanel({ threads: [running], selectedThreadId: running.id });
    expect(screen.getByText("12k tokens · $0.021")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Let it run/ })).not.toBeInTheDocument();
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
        on_ready: "ask",
        configured_on_ready: "ask",
      },
    });
    expect(screen.queryByLabelText("Check each thread with")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^Threads/ }));
    expect(screen.getByText(/claude-haiku-5-5/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("Check each thread with"), "pytest -q");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(handlers.onSaveSettings).toHaveBeenCalledWith("pytest -q", "ask", "off");
    await user.click(screen.getByRole("button", { name: /^Threads/ }));
    await user.click(screen.getByLabelText("Open a pull request"));
    expect(screen.getByText(/Your checkout is not touched/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(handlers.onSaveSettings).toHaveBeenLastCalledWith(null, "pull_request", "off");
    // Threads have no network unless the user picks the registries (#636).
    await user.click(screen.getByRole("button", { name: /^Threads/ }));
    expect(screen.getByLabelText("No network")).toBeChecked();
    await user.click(screen.getByLabelText("Package registries only"));
    expect(screen.getByText(/Nothing else is reachable/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(handlers.onSaveSettings).toHaveBeenLastCalledWith(null, "ask", "registries");
  });

  it("opens the network setting from the thread that lacked a download", async () => {
    const user = userEvent.setup();
    const failed = thread({ status: "failed", live: false, lacked_network: true });
    const handlers = renderPanel({ threads: [failed], counts: { failed: 1 } });
    await user.click(within(screen.getByLabelText("Thread update")).getByRole("button", { name: "Change thread network" }));
    expect(screen.getByLabelText("No network")).toHaveFocus();
    expect(screen.getByText(/Kept for this folder/)).toBeInTheDocument();
    await user.click(screen.getByLabelText("Package registries only"));
    expect(screen.getByText(/Not saved yet/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(handlers.onSaveSettings).toHaveBeenCalledWith(null, "ask", "registries");

    cleanup();
    renderPanel({ threads: [{ ...failed, lacked_network: false }] });
    expect(screen.queryByRole("button", { name: "Change thread network" })).not.toBeInTheDocument();
  });

  it("opens the settings where a report or a reply names them", async () => {
    const user = userEvent.setup();
    const reported = thread({
      status: "ready",
      live: false,
      problems: [{ kind: "environment", detail: "No download. Set Thread network in Thread settings." }],
    });
    const reply = { kind: "assistant" as const, id: "a1", text: "Open **Threads > Thread settings**, not `Thread settings`." };
    renderPanel({ threads: [reported], chat: chat({ timeline: [reply] }) });
    const note = screen.getByRole("note", { name: "Problems the worker reported" });
    await user.click(within(note).getByRole("button", { name: "Thread network" }));
    expect(screen.getByLabelText("No network")).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Close the threads menu" }));
    const inReply = within(document.querySelector(".safe-markdown") as HTMLElement);
    await user.click(inReply.getByRole("button", { name: "Thread settings" }));
    expect(screen.getByLabelText("Check each thread with")).toBeInTheDocument();
  });

  it("offers the thread settings beside the prompt, for the Super-Agent only", async () => {
    const user = userEvent.setup();
    renderPanel();
    await user.click(screen.getByRole("button", { name: "Thread settings" }));
    expect(screen.getByLabelText("Check each thread with")).toBeInTheDocument();
    cleanup();
    renderPanel({ chat: chat({ turnRole: "agent" }), threads: [thread()] });
    expect(screen.queryByRole("button", { name: "Thread settings" })).not.toBeInTheDocument();
  });

  it("opens the settings once when the action list asks", () => {
    const onSettingsShown = vi.fn();
    renderPanel({ settingsAsked: true, onSettingsShown });
    expect(screen.getByLabelText("Check each thread with")).toBeInTheDocument();
    expect(onSettingsShown).toHaveBeenCalledTimes(1);
  });

  it("keeps a merged thread's diff one click away", async () => {
    const user = userEvent.setup();
    const merged = thread({
      status: "merged",
      state: "integrated",
      live: false,
      has_diff: true,
      current_step: "",
      started_at: 100,
      finished_at: 160,
    });
    const handlers = renderPanel({ threads: [merged], counts: { merged: 1 } });
    const update = screen.getByLabelText("Thread update");
    expect(update).toHaveTextContent("Threads finished. 1 merged into your branch.");
    expect(within(update).queryByRole("button", { name: /^Merge$/ })).not.toBeInTheDocument();
    await user.click(within(update).getByRole("button", { name: /Review diff/ }));
    expect(handlers.onReviewThreadDiff).toHaveBeenCalled();
  });

  it("shows a started thread as a live card in the chat, and reports when threads finish", async () => {
    const user = userEvent.setup();
    const started: ToolCallEntry = {
      kind: "tool",
      id: "t1",
      toolCallId: "call-1",
      title: "start_thread",
      toolKind: "other",
      status: "completed",
      rawInput: { title: "Add health route" },
      content: [{ type: "content", content: { type: "text", text: "Started thread: `tkt-aaaaaaaaaa` | queued | Add health route" } }],
      locations: [],
    };
    const working = thread();
    const { rerender } = renderWithTimeline([started], [working]);
    const card = screen.getByLabelText("Thread card Add health route");
    expect(within(card).getByText("Working")).toBeInTheDocument();
    expect(within(card).getByText("shell pytest -q")).toBeInTheDocument();
    expect(screen.getByLabelText("Thread update")).toHaveTextContent("1 thread is working.");
    expect(screen.queryByText("tkt-aaaaaaaaaa")).not.toBeInTheDocument();

    const ready = thread({ status: "ready", live: false, branch: "agent-forge/super/tkt-aaaaaaaaaa", detail: "Checks passed" });
    const handlers = rerender([started], [ready]);
    expect(screen.getByLabelText("Thread update")).toHaveTextContent("Threads finished. Waiting for you: 1 ready, to open a PR, merge or apply.");
    // The card is not repeated in the update; its own buttons act.
    expect(screen.getAllByLabelText(/Thread card/)).toHaveLength(1);
    // A card keeps the branch name for the opened thread.
    expect(screen.queryByText("agent-forge/super/tkt-aaaaaaaaaa")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "More ways to bring in Add health route" }));
    await user.click(screen.getByRole("menuitem", { name: /Merge with git/ }));
    expect(handlers.onIntegrateThread).toHaveBeenCalledWith(ready.id);
    await user.click(screen.getByRole("button", { name: /^Open$/ }));
    expect(handlers.onSelectThread).toHaveBeenCalledWith(ready.id);
  });

  it("puts the Super-Agent's reply above the thread cards it started (#459)", () => {
    const started: ToolCallEntry = {
      kind: "tool",
      id: "t1",
      toolCallId: "call-1",
      title: "start_thread",
      toolKind: "other",
      status: "completed",
      rawInput: { title: "Add health route" },
      content: [{ type: "content", content: { type: "text", text: "Started thread: `tkt-aaaaaaaaaa` | queued | Add health route" } }],
      locations: [],
    };
    renderWithTimeline(
      [
        { kind: "user", id: "u1", text: "Add a health route" },
        started,
        { kind: "assistant", id: "a1", text: "I started one thread for the health route." },
      ],
      [thread()],
    );
    const reply = screen.getByText("I started one thread for the health route.");
    const card = screen.getByLabelText("Thread card Add health route");
    expect(reply.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("disables Merge with the reason while your own changes block it, and keeps Open PR", async () => {
    const user = userEvent.setup();
    const ready = thread({
      status: "ready",
      live: false,
      branch: "agent-forge/super/tkt-aaaaaaaaaa",
      detail: "Checks passed",
      merge_blocked: "You have staged changes to README.md and app.py. Commit or unstage them first.",
    });
    const handlers = renderPanel({ threads: [ready] });
    expect(screen.queryByText(/You have staged changes/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /More ways to bring in/ }));
    const merge = screen.getByRole("menuitem", { name: /Merge with git/ });
    expect(merge).toBeDisabled();
    expect(merge).toHaveTextContent("Waits: You have staged changes to README.md and app.py.");
    expect(screen.queryByRole("button", { name: /Stash/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Open PR/ }));
    expect(handlers.onOpenThreadPullRequest).toHaveBeenCalledWith(ready.id);
  });

  it("offers a way past a clash: resolve with the thread, or apply with markers", async () => {
    const user = userEvent.setup();
    const ready = thread({ status: "ready", live: false, branch: "agent-forge/super/tkt-aaaaaaaaaa" });
    const handlers = renderPanel({
      threads: [ready],
      integrations: {
        [ready.id]: {
          status: "conflict",
          detail: "Not applied: your edits to app.py change the same lines as this thread.",
          files: ["app.py"],
        },
      },
    });
    const card = within(screen.getByLabelText(`Thread card ${ready.title}`));
    await user.click(card.getByRole("button", { name: /Resolve with the thread/ }));
    expect(handlers.onResolveThread).toHaveBeenCalledWith(ready.id);
    await user.click(card.getByRole("button", { name: /Apply with conflict markers/ }));
    expect(handlers.onApplyThreadWithMarkers).toHaveBeenCalledWith(ready.id);
  });

  it("links an opened pull request instead of offering Merge", () => {
    const ready = thread({
      status: "ready",
      live: false,
      branch: "agent-forge/super/tkt-aaaaaaaaaa",
      pr_url: "https://github.com/o/r/pull/7",
    });
    renderPanel({ threads: [ready] });
    expect(screen.getByRole("link", { name: /View pull request/ })).toHaveAttribute("href", "https://github.com/o/r/pull/7");
    expect(screen.queryByRole("menuitem", { name: /Merge/ })).not.toBeInTheDocument();
  });

  it("puts Open PR first with a GitHub remote, and one Apply line without one", async () => {
    const user = userEvent.setup();
    const ready = thread({ status: "ready", live: false, branch: "agent-forge/super/tkt-aaaaaaaaaa" });
    const handlers = renderPanel({ threads: [ready], folder: { git: true, remote: "github", branch: "main" } });
    const card = () => within(screen.getByLabelText(`Thread card ${ready.title}`));
    expect(card().getByRole("button", { name: "Open PR" })).toHaveClass("super-btn-primary");
    expect(screen.queryByRole("button", { name: "Apply" })).not.toBeInTheDocument();
    await user.click(card().getByRole("button", { name: /More ways/ }));
    await user.click(screen.getByRole("menuitem", { name: /Apply only this thread/ }));
    expect(handlers.onApplyThread).toHaveBeenCalledWith(ready.id);

    cleanup();
    renderPanel({ threads: [ready], folder: { git: true, remote: "", branch: "main" }, onApplyThreads: vi.fn() });
    expect(card().queryByRole("button", { name: "Open PR" })).not.toBeInTheDocument();
    expect(card().queryByRole("button", { name: /Apply/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Apply" })).toHaveClass("super-btn-primary");
    await user.click(card().getByRole("button", { name: /More ways/ }));
    expect(screen.getByRole("menuitem", { name: /Merge with git/ })).toBeEnabled();

    cleanup();
    renderPanel({ threads: [ready], folder: { git: false, remote: "", branch: "" }, onApplyThreads: vi.fn() });
    await user.click(card().getByRole("button", { name: /More ways/ }));
    expect(screen.queryByRole("menuitem", { name: /Merge with git/ })).not.toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: /Apply only this thread/ })).toBeInTheDocument();
  });

  it("explains a folder that is not a git repository and offers to make it one", async () => {
    const user = userEvent.setup();
    const onMakeGitRepository = vi.fn();
    renderPanel({ folder: { git: false, remote: "", branch: "" }, onMakeGitRepository });
    expect(screen.getByRole("note")).toHaveTextContent("This folder is not a git repository.");
    await user.click(screen.getByRole("button", { name: "Make it a git repository" }));
    expect(onMakeGitRepository).toHaveBeenCalled();
  });

  it("says that the history of repositories inside the folder is not copied", () => {
    const names = ["api", "web", "libs/a", "libs/b"];
    const plain = { git: false, remote: "", branch: "" };
    renderPanel({ folder: { ...plain, repositories: names, repositories_count: 4 } });
    expect(screen.getByRole("note")).toHaveTextContent(
      "Copied without their git history: api, web, libs/a and 1 more.",
    );
    cleanup();
    renderPanel({ folder: { ...plain, repositories: [], repositories_count: 0 } });
    expect(screen.getByRole("note")).not.toHaveTextContent("git history");
  });

  it("offers Pull once a thread's pull request merged on GitHub", async () => {
    const user = userEvent.setup();
    const merged = thread({
      status: "merged",
      live: false,
      pr_url: "https://github.com/o/r/pull/7",
      pr_state: "merged",
      landed: "pr_merged",
      needs_pull: true,
      detail: "Merged on GitHub. Pull to bring it into your branch.",
    });
    const handlers = renderPanel({ threads: [merged], folder: { git: true, remote: "github", branch: "main" } });
    await user.click(screen.getByRole("button", { name: /^Pull$/ }));
    expect(handlers.onPull).toHaveBeenCalled();
  });

  it("finds the thread a tool call is about, and words the update", () => {
    const entry = {
      rawInput: { thread_id: "tkt-0123456789" },
      content: [],
    } as unknown as ToolCallEntry;
    expect(threadIdOf(entry)).toBe("tkt-0123456789");
    expect(updateSentence([thread({ status: "needs_you", live: false }), thread({ status: "ready", live: false })])).toBe(
      "Threads finished. Waiting for you: 1 ready, to open a PR, merge or apply, 1 needs you.",
    );
  });

  it("shows a problem the worker reported on its card and in the update", () => {
    const started: ToolCallEntry = {
      kind: "tool",
      id: "t1",
      toolCallId: "call-1",
      title: "start_thread",
      toolKind: "other",
      status: "completed",
      rawInput: { title: "Add health route" },
      content: [{ type: "content", content: { type: "text", text: "Started thread: `tkt-aaaaaaaaaa` | queued | Add health route" } }],
      locations: [],
    };
    const reported = thread({
      status: "ready",
      live: false,
      unchecked: true,
      branch: "agent-forge/super/tkt-aaaaaaaaaa",
      problems: [{ kind: "environment", detail: "mvn test could not run offline." }],
    });
    renderWithTimeline([started], [reported]);
    const note = within(screen.getByLabelText("Thread card Add health route")).getByRole("note", {
      name: "Problems the worker reported",
    });
    expect(note).toHaveTextContent("The worker reported a problem");
    expect(note).toHaveTextContent("mvn test could not run offline.");
    expect(screen.getByLabelText("Thread update")).toHaveTextContent("1 worker reported a problem: see its card.");
    expect(updateSentence([thread({ status: "ready", live: false })])).not.toContain("reported a problem");
  });

  it("never counts unchecked work as plain ready", () => {
    const threads = [
      thread({ status: "ready", live: false }),
      thread({ status: "ready", unchecked: true, live: false }),
      thread({ status: "ready", unchecked: true, live: false }),
    ];
    expect(updateSentence(threads)).toBe(
      "Threads finished. Waiting for you: 1 ready, to open a PR, merge or apply, " +
        "2 ready but unchecked, to review before you merge.",
    );
    expect(earlierSentence(threads)).toBe("From earlier chats: 1 to merge or apply, 2 unchecked, to review.");
    render(
      <ThreadsMenu
        tab="threads"
        onTab={() => {}}
        onClose={() => {}}
        counts={{ ready: 3 }}
        unchecked={2}
        parts={{ threads: <p>list</p> }}
      />,
    );
    expect(screen.getByTitle("1 ready")).toHaveTextContent("1 ready");
    expect(screen.getByTitle("2 unchecked")).toHaveTextContent("2 unchecked");
  });

  it("says queued threads are queued, not working", () => {
    const threads = [
      thread(),
      thread({ status: "queued", current_step: "", detail: "Waits for a running thread to finish" }),
    ];
    expect(updateSentence(threads)).toBe("1 thread is working, 1 queued.");
    expect(updateSentence([threads[1]])).toBe("1 thread is queued.");
  });

  it("formats elapsed time", () => {
    expect(formatElapsed(null, null, 100)).toBe("");
    expect(formatElapsed(100, 145, 0)).toBe("45s");
    expect(formatElapsed(0, null, 185)).toBe("");
    expect(formatElapsed(10, null, 200)).toBe("3m");
    expect(formatElapsed(1, 3_901, 0)).toBe("1h 5m");
  });
});

describe("a thread that waits for an update or lost its earlier work", () => {
  const behind = thread({
    status: "needs_you",
    state: "blocked_on_human",
    live: false,
    behind: { branch: "main", upstream: "origin/main", count: 21 },
  });

  it("offers to update first or to start anyway, on its page", async () => {
    const user = userEvent.setup();
    const handlers = renderPanel({ threads: [behind], selectedThreadId: behind.id });
    const page = within(screen.getByLabelText(`Thread ${behind.title}`));
    // "Let it run" would ask the same question again.
    expect(page.queryByRole("button", { name: "Let it run" })).not.toBeInTheDocument();
    await user.click(page.getByRole("button", { name: "Update and start" }));
    expect(handlers.onPull).toHaveBeenCalledOnce();
    await user.click(page.getByRole("button", { name: "Start anyway" }));
    expect(handlers.onApproveThread).toHaveBeenCalledWith(behind.id);
  });

  it("offers to fix or only check again a change whose check failed", async () => {
    const user = userEvent.setup();
    const failed = thread({
      status: "needs_you",
      state: "blocked_on_human",
      live: false,
      branch: "agent-forge/super/tkt-aaaaaaaaaa-a2",
      can_recheck: true,
    });
    const handlers = renderPanel({ threads: [failed], selectedThreadId: failed.id });
    const page = within(screen.getByLabelText(`Thread ${failed.title}`));
    expect(page.queryByRole("button", { name: "Let it run" })).not.toBeInTheDocument();
    // Work whose check failed offers no way to land.
    expect(page.queryByRole("button", { name: "Open PR" })).not.toBeInTheDocument();
    expect(page.getByText(/cannot land until its check passes/)).toBeInTheDocument();
    await user.click(page.getByRole("button", { name: "Check again" }));
    expect(handlers.onRecheckThread).toHaveBeenCalledWith(failed.id);
    await user.click(page.getByRole("button", { name: "Try to fix" }));
    expect(handlers.onApproveThread).toHaveBeenCalledWith(failed.id);
  });

  it("offers the earlier finished work after a failed rerun", async () => {
    const user = userEvent.setup();
    const failed = thread({ status: "failed", state: "failed", live: false, earlier_result: true });
    const handlers = renderPanel({ threads: [failed], selectedThreadId: failed.id });
    const page = within(screen.getByLabelText(`Thread ${failed.title}`));
    await user.click(page.getByRole("button", { name: "Use earlier result" }));
    expect(handlers.onUseEarlierResult).toHaveBeenCalledWith(failed.id);
  });
});

describe("cardsAfterReply", () => {
  const tool = (id: string, title: string): ToolCallEntry => ({
    kind: "tool",
    id,
    toolCallId: id,
    title,
    toolKind: "other",
    status: "completed",
    rawInput: {},
    content: [],
    locations: [],
  });
  const isCard = (entry: ToolCallEntry) => entry.title === "start_thread";

  it("moves cards below the last reply of their own turn only", () => {
    const card1 = tool("c1", "start_thread");
    const read = tool("r1", "read_file");
    const card2 = tool("c2", "start_thread");
    const timeline = [
      { kind: "user" as const, id: "u1", text: "go" },
      card1,
      read,
      { kind: "assistant" as const, id: "a1", text: "Started one." },
      { kind: "user" as const, id: "u2", text: "again" },
      card2,
    ];
    expect(cardsAfterReply(timeline, isCard).map((e) => e.id)).toEqual(["u1", "r1", "a1", "c1", "u2", "c2"]);
  });

  it("returns the same array when nothing moves", () => {
    const timeline = [{ kind: "user" as const, id: "u1", text: "hi" }, { kind: "assistant" as const, id: "a1", text: "hello" }];
    expect(cardsAfterReply(timeline, isCard)).toBe(timeline);
  });
});

describe("thread tabs", () => {
  it("keeps several threads open as tabs beside the chat, each with its own prompt box", async () => {
    const user = userEvent.setup();
    const first = thread({ id: "tkt-1111111111", title: "Add health route", status: "ready", live: false });
    const second = thread({ id: "tkt-2222222222", title: "Document health", status: "running" });
    const onSelectThread = vi.fn();
    const base = {
      chat: chat(),
      threads: [first, second],
      counts: {},
      settings: null,
      threadDetail: null,
      busy: false,
      modelLabel: "anthropic / claude-haiku-5-5",
      onSelectThread,
      onMessageThread: vi.fn(),
      };
    const { rerender } = render(<ChatPanel {...base} selectedThreadId={first.id} />);
    rerender(<ChatPanel {...base} selectedThreadId={second.id} />);

    const tabs = screen.getByRole("tablist", { name: "Open threads" });
    expect(within(tabs).getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
      "Add health route",
      "Document health",
    ]);
    expect(within(tabs).getByRole("tab", { name: /Document health/ })).toHaveAttribute("aria-selected", "true");
    // The Super-Agent keeps its prompt box; the active thread has its own.
    expect(screen.getByLabelText("Agent prompt")).toBeInTheDocument();
    expect(screen.getByLabelText("Message thread Document health")).toBeInTheDocument();

    await user.click(within(tabs).getByRole("tab", { name: /Add health route/ }));
    expect(onSelectThread).toHaveBeenLastCalledWith(first.id);
    await user.click(screen.getByRole("button", { name: "Close thread Document health" }));
    expect(onSelectThread).toHaveBeenLastCalledWith(first.id);
    expect(within(tabs).getAllByRole("tab")).toHaveLength(1);
    cleanup();
  });

  it("folds waiting threads from earlier chats under one line (#741)", async () => {
    const user = userEvent.setup();
    const old = thread({
      id: "tkt-oldoldold1",
      title: "Old blocked work",
      status: "needs_you",
      live: false,
      current_step: "",
      chat_id: "sess_before_restart",
    });
    const legacy = thread({ id: "tkt-legacy0001", title: "Legacy thread", status: "failed", live: false, chat_id: "" });
    const mine = thread({ id: "tkt-mine000001", title: "This chat's work", status: "failed", live: false });
    // An answer another chat already gave waits for nothing.
    const read = thread({ id: "tkt-read000001", title: "Old answer", status: "answered", live: false, chat_id: "sess_old" });
    renderPanel({ threads: [old, legacy, mine, read] });
    const update = screen.getByLabelText("Thread update");
    expect(update).toHaveTextContent("From earlier chats: 1 needs you, 1 failed.");
    expect(within(update).getByLabelText("Thread card This chat's work")).toBeInTheDocument();
    expect(within(update).queryByLabelText("Thread card Old blocked work")).toBeNull();
    await user.click(within(update).getByRole("button", { name: "Show them" }));
    const earlier = within(update).getByLabelText("From earlier chats");
    expect(within(earlier).getByLabelText("Thread card Old blocked work")).toBeInTheDocument();
    expect(within(earlier).getByLabelText("Thread card Legacy thread")).toBeInTheDocument();
    cleanup();
  });

  it("shows a read-only thread as answered, with nothing to apply or merge", () => {
    const answered = thread({
      title: "Test sandbox internet access",
      kind: "investigate",
      status: "answered",
      live: false,
      current_step: "",
    });
    renderPanel({ threads: [answered], folder: { git: true, remote: "github", branch: "main" } });
    const card = screen.getByLabelText("Thread card Test sandbox internet access");
    expect(card).toHaveTextContent("Answered");
    expect(card).not.toHaveTextContent("Ready");
    expect(within(card).queryByRole("button", { name: /Apply|Merge|Open PR/ })).toBeNull();
    expect(updateSentence([answered])).toBe("Threads finished. Waiting for you: 1 answered, to read.");
    cleanup();
    // It is over, so its view offers no Discard, and no empty Steps section.
    renderPanel({ threads: [answered], selectedThreadId: answered.id });
    const view = screen.getByLabelText("Thread Test sandbox internet access");
    expect(within(view).queryByRole("button", { name: /Discard|Stop/ })).toBeNull();
    expect(within(view).queryByText("Steps")).toBeNull();
    cleanup();
  });

  it("cuts a long problem report to its first sentence, with the rest on demand", () => {
    const long =
      "Maven could not download surefire because the sandbox has no network. " +
      "The full log follows with every repository it tried and each error it printed.";
    expect(problemSummary(long)).toBe("Maven could not download surefire because the sandbox has no network.");
    expect(problemSummary("Short.")).toBe("Short.");
    const unbroken = "word ".repeat(60).trim();
    const cut = problemSummary(unbroken);
    expect(cut.length).toBeLessThanOrEqual(161);
    expect(cut.endsWith("…")).toBe(true);
  });
});
