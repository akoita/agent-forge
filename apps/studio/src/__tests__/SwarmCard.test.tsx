import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { AgentPanelProps } from "../components/AgentPanel";
import { SuperAgentPanel } from "../components/SuperAgentPanel";
import { SwarmCard, SwarmView, formatTokens, formatUsd, swarmIdOf } from "../components/SwarmCard";
import type { ToolCallEntry } from "../components/ToolCallCard";
import type { SuperSwarm, SwarmCandidate, SwarmMemberRow } from "../types/workspace";

function member(overrides: Partial<SwarmMemberRow> = {}): SwarmMemberRow {
  return {
    title: "Attempt 1",
    role: "attempt",
    provider: "anthropic",
    model: "claude-haiku-5-5",
    thread_id: "tkt-1111111111",
    status: "running",
    detail: "",
    tokens: 14_633,
    cost_usd: 0.0005,
    ...overrides,
  };
}

function swarm(overrides: Partial<SuperSwarm> = {}): SuperSwarm {
  return {
    id: "swm-aaaaaaaaaa",
    title: "Add clamp",
    goal: "Add clamp() so the tests pass.",
    pattern: "best_of_n",
    state: "running",
    detail: "",
    caps: { members: 2, max_cost_usd: 0.5, max_minutes: 10, max_tokens: null, stop_after_ready: null },
    usage: { tokens: 29_271, cost_usd: 0.0010, elapsed_seconds: 8 },
    members: [member(), member({ title: "Attempt 2", thread_id: "tkt-2222222222" })],
    counts: { running: 2 },
    selection: {},
    created_at: "2026-12-01T00:00:00Z",
    started_at: "2026-12-01T00:00:01Z",
    finished_at: "",
    live: true,
    ...overrides,
  };
}

function candidate(overrides: Partial<SwarmCandidate> = {}): SwarmCandidate {
  return {
    thread_id: "tkt-1111111111",
    title: "Attempt 1",
    provider: "anthropic",
    model: "claude-haiku-5-5",
    branch: "agent-forge/super/tkt-1111111111-a1",
    checked: true,
    check_summary: "Independent check passed: `python -m pytest -q`",
    diff: { files: 1, insertions: 5, deletions: 0 },
    note: "I added clamp() and both tests pass.",
    tokens: 14_633,
    cost_usd: 0.0005,
    chosen: false,
    ...overrides,
  };
}

describe("swarm formatting", () => {
  it("shows small costs and token counts readably", () => {
    expect(formatUsd(0.0005)).toBe("$0.0005");
    expect(formatUsd(0.5)).toBe("$0.50");
    expect(formatTokens(980)).toBe("980");
    expect(formatTokens(14_633)).toBe("14.6k");
  });

  it("finds the swarm id in a start_swarm result", () => {
    const entry = {
      kind: "tool",
      id: "t1",
      toolCallId: "c1",
      title: "start_swarm",
      toolKind: "other",
      status: "completed",
      rawInput: {},
      content: [{ type: "content", content: { type: "text", text: "Started swarm: `swm-0123abcd99` | running" } }],
      locations: [],
    } as ToolCallEntry;
    expect(swarmIdOf(entry)).toBe("swm-0123abcd99");
  });
});

describe("SwarmCard", () => {
  it("shows the pattern, cost against the cap, and one lane per member", async () => {
    const user = userEvent.setup();
    const onOpenThread = vi.fn();
    const onCancel = vi.fn();
    render(<SwarmCard swarm={swarm()} busy={false} onOpen={vi.fn()} onOpenThread={onOpenThread} onCancel={onCancel} />);
    const card = screen.getByRole("region", { name: "Swarm Add clamp" });
    expect(card).toHaveTextContent("Best of N · 2 members");
    expect(within(card).getByText("$0.0010 of $0.50 · 29.3k tokens")).toBeInTheDocument();
    expect(within(card).getByRole("meter", { name: "Cost against the cap" })).toBeInTheDocument();
    const lanes = within(card).getByRole("list", { name: "Members" });
    expect(within(lanes).getAllByRole("listitem")).toHaveLength(2);
    await user.click(within(card).getByRole("button", { name: "Open thread Attempt 2" }));
    expect(onOpenThread).toHaveBeenCalledWith("tkt-2222222222");
    await user.click(within(card).getByRole("button", { name: /Stop swarm/ }));
    expect(onCancel).toHaveBeenCalled();
  });

  it("folds waiting and cancelled lanes but keeps failed ones visible", async () => {
    const user = userEvent.setup();
    const s = swarm({
      state: "selecting",
      detail: "1 member ready; stopped the rest.",
      members: [
        member({ status: "ready", detail: "Checks passed" }),
        member({ title: "Attempt 2", thread_id: "tkt-2", status: "failed", detail: "tests failed" }),
        member({ title: "Attempt 3", thread_id: "tkt-3", status: "cancelled" }),
        member({ title: "Attempt 4", thread_id: "", status: "planned" }),
      ],
    });
    render(<SwarmCard swarm={s} busy={false} onOpen={vi.fn()} />);
    const lanes = screen.getByRole("list", { name: "Members" });
    expect(within(lanes).getByText("tests failed")).toBeInTheDocument();
    expect(within(lanes).queryByText(/Attempt 3/)).not.toBeInTheDocument();
    const fold = within(lanes).getByRole("button", { name: /1 cancelled, 1 waiting/ });
    await user.click(fold);
    expect(within(lanes).getByText(/Attempt 3/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Compare/ })).toBeInTheDocument();
    expect(screen.getByText("1 member ready; stopped the rest.")).toBeInTheDocument();
  });

  it("offers no stop button once the swarm ended", () => {
    render(<SwarmCard swarm={swarm({ state: "integrated" })} busy={false} onOpen={vi.fn()} onCancel={vi.fn()} />);
    expect(screen.queryByRole("button", { name: /Stop swarm/ })).not.toBeInTheDocument();
  });
});

describe("SwarmView", () => {
  it("shows a loading state until the swarm is known", () => {
    render(<SwarmView detail={null} summary={null} busy={false} onBack={vi.fn()} />);
    expect(screen.getByText(/Loading the swarm/)).toBeInTheDocument();
  });

  it("compares ready members side by side and lets the user choose and merge", async () => {
    const user = userEvent.setup();
    const onChoose = vi.fn();
    const onIntegrate = vi.fn();
    const loadPatch = vi.fn(async (id: string) =>
      id === "tkt-1111111111" ? "@@ -1 +1,5 @@\n+def clamp(v, lo, hi):\n-old" : "",
    );
    const selecting = swarm({ state: "selecting", detail: "2 of 2 members ready." });
    const { rerender } = render(
      <SwarmView
        detail={{
          swarm: selecting,
          candidates: [candidate(), candidate({ thread_id: "tkt-2222222222", title: "Attempt 2", checked: false, check_summary: "" })],
        }}
        summary={selecting}
        busy={false}
        onBack={vi.fn()}
        onChoose={onChoose}
        onIntegrate={onIntegrate}
        loadPatch={loadPatch}
      />,
    );
    const compare = screen.getByRole("region", { name: "Compare" });
    const first = within(compare).getByRole("article", { name: "Candidate Attempt 1" });
    const second = within(compare).getByRole("article", { name: "Candidate Attempt 2" });
    expect(first).toHaveTextContent("Independent check passed");
    expect(first).toHaveTextContent("1 file, +5 −0");
    expect(first).toHaveTextContent("I added clamp() and both tests pass.");
    expect(second).toHaveTextContent("Not checked");
    await waitFor(() => expect(within(first).getByLabelText("Change")).toHaveTextContent("def clamp"));
    await waitFor(() => expect(within(second).getByText("No changes.")).toBeInTheDocument());
    expect(screen.queryByRole("button", { name: /Merge/ })).not.toBeInTheDocument();
    await user.click(within(second).getByRole("button", { name: "Choose Attempt 2" }));
    expect(onChoose).toHaveBeenCalledWith("tkt-2222222222");

    const ready = swarm({ state: "ready", selection: { thread_id: "tkt-2222222222", title: "Attempt 2", by: "user" } });
    rerender(
      <SwarmView
        detail={{ swarm: ready, candidates: [candidate(), candidate({ thread_id: "tkt-2222222222", title: "Attempt 2", chosen: true })] }}
        summary={ready}
        busy={false}
        onBack={vi.fn()}
        onChoose={onChoose}
        onIntegrate={onIntegrate}
        loadPatch={loadPatch}
      />,
    );
    expect(within(screen.getByRole("article", { name: "Candidate Attempt 2" })).getByText("Chosen")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Merge Attempt 2" }));
    expect(onIntegrate).toHaveBeenCalled();
    // Patches load once per candidate, not on every render.
    expect(loadPatch).toHaveBeenCalledTimes(2);
  });

  it("marks the judge's pick with its confidence and reason, and says when it is still judging", () => {
    const judged = swarm({
      state: "selecting",
      judgment: {
        recommended: "tkt-2222222222",
        title: "Attempt 2",
        confidence: 0.82,
        policies: ["llm"],
        reason: "Smaller change with a passing check.",
      },
    });
    const candidates = [candidate(), candidate({ thread_id: "tkt-2222222222", title: "Attempt 2", recommended: true })];
    const { rerender } = render(
      <SwarmView detail={{ swarm: judged, candidates }} summary={judged} busy={false} onBack={vi.fn()} onChoose={vi.fn()} />,
    );
    const second = screen.getByRole("article", { name: "Candidate Attempt 2" });
    expect(within(second).getByText("Judge's pick · 82%")).toBeInTheDocument();
    expect(second).toHaveTextContent("Judge: Smaller change with a passing check.");
    const first = screen.getByRole("article", { name: "Candidate Attempt 1" });
    expect(within(first).queryByText(/Judge's pick/)).not.toBeInTheDocument();
    // The user can still choose any member.
    expect(within(first).getByRole("button", { name: "Choose Attempt 1" })).toBeInTheDocument();

    const judging = swarm({ state: "selecting", judging: true });
    rerender(
      <SwarmView detail={{ swarm: judging, candidates: [candidate()] }} summary={judging} busy={false} onBack={vi.fn()} />,
    );
    expect(screen.getByText(/The judge is comparing the ready members/)).toBeInTheDocument();
  });

  it("shows a split swarm's parts, its whole-goal check, and one merge for all parts", async () => {
    const user = userEvent.setup();
    const onIntegrate = vi.fn();
    const split = swarm({
      pattern: "split",
      state: "ready",
      detail: "All 2 parts merged and the whole-goal check passed.",
      branch: "agent-forge/super/swm-aaaaaaaaaa",
      check: { status: "passed", summary: "Independent check passed: `pytest -q`" },
      members: [
        member({ title: "Endpoint", status: "ready", merged: true, check_command: "pytest tests/test_api.py" }),
        member({ title: "Readme", thread_id: "tkt-2222222222", status: "ready", merged: true, depends_on: ["Endpoint"], restarts: 1 }),
      ],
    });
    render(<SwarmView detail={{ swarm: split, candidates: [] }} summary={split} busy={false} onBack={vi.fn()} onIntegrate={onIntegrate} />);
    const check = screen.getByRole("region", { name: "Whole-goal check" });
    expect(check).toHaveTextContent("Whole-goal check passed");
    expect(check).toHaveTextContent("agent-forge/super/swm-aaaaaaaaaa");
    expect(screen.getByText("After Endpoint · On the swarm branch · Restarted after a conflict")).toBeInTheDocument();
    expect(screen.getByText("Checked with pytest tests/test_api.py · On the swarm branch")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Compare" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Merge all parts" }));
    expect(onIntegrate).toHaveBeenCalled();
  });

  it("shows a review report with refuted claims folded and offers one fix thread", async () => {
    const user = userEvent.setup();
    const onIntegrate = vi.fn();
    const review = swarm({
      pattern: "review",
      state: "ready",
      detail: "1 of 2 claims hold; 1 refuted.",
      members: [member({ title: "Correctness review", status: "ready" })],
      report: {
        kept: 1,
        refuted: 1,
        claims: [
          { id: 1, title: "Division by zero", file: "app.py", line: 4, detail: "div(1, 0) raises.", verdict: "holds", reason: "No zero check." },
          { id: 2, title: "Unused import", file: "app.py", line: 1, detail: "os is unused.", verdict: "refuted", reason: "os is used on line 9." },
        ],
      },
    });
    render(<SwarmView detail={{ swarm: review, candidates: [] }} summary={review} busy={false} onBack={vi.fn()} onIntegrate={onIntegrate} />);
    const report = screen.getByRole("region", { name: "Review report" });
    expect(report).toHaveTextContent("1 of 2 claims hold");
    expect(report).toHaveTextContent("Division by zero");
    expect(report).toHaveTextContent("app.py:4");
    expect(report).toHaveTextContent("Checker: No zero check.");
    expect(within(report).getByText("1 refuted and dropped")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Merge/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Start a fix thread" }));
    expect(onIntegrate).toHaveBeenCalled();
  });

  it("shows hypothesis verdicts, supported first, and offers a fix only when one held up", async () => {
    const user = userEvent.setup();
    const onIntegrate = vi.fn();
    const rows = [
      { title: "Hypothesis 1", hypothesis: "The cache is stale", thread_id: "tkt-1", status: "ok", verdict: "rejected" as const, evidence: "Cleared it; still fails.", fix: "" },
      { title: "Hypothesis 2", hypothesis: "ratio() divides by zero", thread_id: "tkt-2", status: "ok", verdict: "supported" as const, evidence: "test_ratio fails with ZeroDivisionError.", fix: "Return 0.0 when b is 0." },
    ];
    const found = swarm({ pattern: "hypothesis", state: "ready", detail: "1 of 2 hypotheses held up", report: { hypotheses: rows, supported: 1 } });
    const { unmount } = render(<SwarmView detail={{ swarm: found, candidates: [] }} summary={found} busy={false} onBack={vi.fn()} onIntegrate={onIntegrate} />);
    const report = screen.getByRole("region", { name: "Hypotheses" });
    expect(report).toHaveTextContent("1 of 2 hypotheses held up");
    const items = within(report).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Supported");
    expect(items[0]).toHaveTextContent("Suggested fix: Return 0.0 when b is 0.");
    expect(items[1]).toHaveTextContent("Rejected");
    await user.click(screen.getByRole("button", { name: "Start a fix thread" }));
    expect(onIntegrate).toHaveBeenCalled();
    unmount();
    const none = swarm({ pattern: "hypothesis", state: "ready", report: { hypotheses: rows.map((r) => ({ ...r, verdict: "rejected" as const })), supported: 0 } });
    render(<SwarmView detail={{ swarm: none, candidates: [] }} summary={none} busy={false} onBack={vi.fn()} onIntegrate={onIntegrate} />);
    expect(screen.queryByRole("button", { name: "Start a fix thread" })).not.toBeInTheDocument();
  });

  it("lists each member's outcome when no member is ready", () => {
    const failed = swarm({
      state: "failed",
      detail: "No member finished with a ready change.\nAttempt 1: failed (tests failed)\nAttempt 2: failed (tests failed)",
    });
    render(<SwarmView detail={{ swarm: failed, candidates: [] }} summary={failed} busy={false} onBack={vi.fn()} />);
    const outcome = screen.getByRole("region", { name: "Outcome" });
    expect(outcome).toHaveTextContent("No member finished with a ready change.");
    expect(within(outcome).getAllByRole("listitem")).toHaveLength(2);
    expect(screen.queryByRole("region", { name: "Compare" })).not.toBeInTheDocument();
  });

  it("keeps long changes short until asked", async () => {
    const user = userEvent.setup();
    const long = Array.from({ length: 120 }, (_, i) => `+line ${i}`).join("\n");
    const s = swarm({ state: "selecting" });
    render(
      <SwarmView
        detail={{ swarm: s, candidates: [candidate()] }}
        summary={s}
        busy={false}
        onBack={vi.fn()}
        loadPatch={async () => long}
      />,
    );
    const button = await screen.findByRole("button", { name: "Show all 120 lines" });
    expect(screen.queryByText("+line 119")).not.toBeInTheDocument();
    await user.click(button);
    expect(screen.getByText("+line 119")).toBeInTheDocument();
  });
});

function chat(timeline: AgentPanelProps["timeline"]): AgentPanelProps {
  return {
    connected: true,
    connectionState: "connected",
    sessions: [],
    activeSessionId: "sess_sup",
    configOptions: [],
    availableCommands: [],
    planEntries: [],
    timeline,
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
  };
}

describe("SuperAgentPanel with swarms", () => {
  it("shows a started swarm as a card in the chat and lists swarms above it", async () => {
    const user = userEvent.setup();
    const onSelectSwarm = vi.fn();
    const started = {
      kind: "tool",
      id: "t1",
      toolCallId: "c1",
      title: "start_swarm",
      toolKind: "other",
      status: "completed",
      rawInput: {},
      content: [{ type: "content", content: { type: "text", text: "Started swarm: `swm-aaaaaaaaaa` | running" } }],
      locations: [],
    } as ToolCallEntry;
    render(
      <SuperAgentPanel
        chat={chat([started])}
        threads={[]}
        counts={{}}
        settings={null}
        selectedThreadId={null}
        threadDetail={null}
        busy={false}
        modelLabel=""
        onSelectThread={vi.fn()}
        onMessageThread={vi.fn()}
        onClose={vi.fn()}
        swarms={[swarm()]}
        onSelectSwarm={onSelectSwarm}
      />,
    );
    const card = screen.getByRole("region", { name: "Swarm Add clamp" });
    await user.click(within(card).getByRole("button", { name: /^Open$/ }));
    expect(onSelectSwarm).toHaveBeenCalledWith("swm-aaaaaaaaaa");
    // The swarm summary lives in the header; the list opens from it.
    const chip = screen.getByRole("button", { name: /Swarms/ });
    expect(chip).toHaveTextContent("1 open");
    expect(chip).toHaveTextContent("Experimental");
    expect(screen.queryByRole("region", { name: "Swarms" })).toBeNull();
    await user.click(chip);
    const list = screen.getByRole("region", { name: "Swarms" });
    expect(within(list).getByRole("button", { name: /Add clamp/ })).toBeInTheDocument();
  });

  it("shows the Swarms chip before any swarm exists and turns swarms on from it", async () => {
    const user = userEvent.setup();
    const onSetSwarmsEnabled = vi.fn();
    const props = {
      chat: chat([]),
      threads: [],
      counts: {},
      settings: null,
      selectedThreadId: null,
      threadDetail: null,
      busy: false,
      modelLabel: "",
      onSelectThread: vi.fn(),
      onMessageThread: vi.fn(),
      onClose: vi.fn(),
      swarms: [],
      onSelectSwarm: vi.fn(),
      onSetSwarmsEnabled,
    };
    const { rerender } = render(<SuperAgentPanel {...props} swarmsEnabled={false} />);
    const chip = screen.getByRole("button", { name: /Swarms/ });
    expect(chip).toHaveTextContent("off");
    expect(chip).toHaveTextContent("Experimental");
    await user.click(chip);
    const menu = screen.getByRole("region", { name: "Swarms" });
    expect(menu).toHaveTextContent("Off for this folder");
    await user.click(within(menu).getByRole("button", { name: "Turn on swarms" }));
    expect(onSetSwarmsEnabled).toHaveBeenCalledWith(true);

    rerender(<SuperAgentPanel {...props} swarmsEnabled />);
    const on = screen.getByRole("region", { name: "Swarms" });
    expect(on).toHaveTextContent("On for this folder");
    expect(within(on).getByRole("list", { name: "Try asking" })).toHaveTextContent("Try this three ways");
    expect(screen.getByRole("button", { name: /Swarms/ })).not.toHaveTextContent("off");
    await user.click(within(on).getByRole("button", { name: "Turn off" }));
    expect(onSetSwarmsEnabled).toHaveBeenLastCalledWith(false);
  });

  it("hides the Swarms chip when the bridge has no swarms", () => {
    render(
      <SuperAgentPanel
        chat={chat([])}
        threads={[]}
        counts={{}}
        settings={null}
        selectedThreadId={null}
        threadDetail={null}
        busy={false}
        modelLabel=""
        onSelectThread={vi.fn()}
        onMessageThread={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: /Swarms/ })).toBeNull();
  });
});
