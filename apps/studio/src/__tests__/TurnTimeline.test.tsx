import { act, render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ActivityGroup } from "../components/ActivityGroup";
import { groupTimeline } from "../components/AgentPanel";
import { ToolCallCard, type ToolCallEntry } from "../components/ToolCallCard";
import { useAcpSession, type TimelineEntry } from "../hooks/useAcpSession";
import type { ACPTransport, SessionUpdate } from "../types/acp";
import { lineDiff, summarizeSteps } from "../utils/toolSummary";

function tool(overrides: Partial<ToolCallEntry>): ToolCallEntry {
  return {
    kind: "tool",
    id: overrides.toolCallId ?? "t",
    toolCallId: "t",
    title: "run_shell",
    toolKind: "execute",
    status: "completed",
    content: [],
    locations: [],
    ...overrides,
  };
}

const readA = tool({ toolCallId: "r1", id: "r1", title: "read_file", toolKind: "read", rawInput: { path: "src/a.py" } });
const readB = tool({ toolCallId: "r2", id: "r2", title: "read_file", toolKind: "read", rawInput: { path: "src/b.py" } });
const tests = tool({
  toolCallId: "s1",
  id: "s1",
  rawInput: { command: "pytest -q" },
  content: [{ type: "content", content: { type: "text", text: "3 passed\n" } }],
  rawOutput: { exit_code: 0, duration_ms: 1234 },
});
const edit = tool({
  toolCallId: "e1",
  id: "e1",
  title: "edit_file",
  toolKind: "edit",
  rawInput: { path: "app.py" },
  content: [
    {
      type: "diff",
      path: "/workspace/app.py",
      oldText: "a = 1\nb = 2\nc = 3\nd = 4\ne = 5\nf = 6\ng = 7\n",
      newText: "a = 1\nb = 20\nc = 3\nd = 4\ne = 5\nf = 6\ng = 70\nh = 8\n",
    },
  ],
});

const noop = (): void => {};

describe("typed tool cards", () => {
  it("says what each step did instead of naming the tool", () => {
    render(
      <>
        <ToolCallCard entry={readA} onOpenLocation={noop} />
        <ToolCallCard entry={tests} onOpenLocation={noop} />
        <ToolCallCard entry={edit} onOpenLocation={noop} />
        <ToolCallCard
          entry={tool({ toolCallId: "g", id: "g", title: "search_codebase", toolKind: "search", rawInput: { pattern: "TODO" } })}
          onOpenLocation={noop}
        />
      </>,
    );
    expect(screen.getByRole("button", { name: /Read src\/a\.py/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Ran pytest -q.*1\.2s/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Edited app\.py \+3 −2/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Searched TODO/ })).toBeInTheDocument();
  });

  it("previews an edit as a diff with its hunks", async () => {
    const user = userEvent.setup();
    render(<ToolCallCard entry={edit} onOpenLocation={noop} />);
    await user.click(screen.getByRole("button", { name: /Edited app\.py/ }));
    const diff = screen.getByLabelText("Changes to app.py");
    expect(diff).toHaveTextContent("- b = 2");
    expect(diff).toHaveTextContent("+ b = 20");
    expect(diff).toHaveTextContent("+ h = 8");
    expect(screen.getByText(/2 hunks/)).toBeInTheDocument();
  });

  it("falls back to raw JSON for a tool it does not know", async () => {
    const user = userEvent.setup();
    render(
      <ToolCallCard
        entry={tool({ toolCallId: "x", id: "x", title: "mystery", toolKind: "other", rawInput: { depth: 3 } })}
        onOpenLocation={noop}
      />,
    );
    await user.click(screen.getByRole("button", { name: /mystery/ }));
    expect(screen.getByText(/"depth": 3/)).toBeInTheDocument();
  });

  it("shows a running command's output live, then its exit code", () => {
    const running = tool({
      toolCallId: "live",
      id: "live",
      status: "in_progress",
      rawInput: { command: "npm test" },
      liveOutput: "collecting…\n",
    });
    const { rerender } = render(<ToolCallCard entry={running} onOpenLocation={noop} />);
    // Open by itself while it runs.
    expect(screen.getByLabelText("Output of npm test")).toHaveTextContent("$ npm test collecting…");
    expect(screen.getByRole("button", { name: /Running npm test/ })).toBeInTheDocument();

    rerender(
      <ToolCallCard
        entry={{
          ...running,
          status: "failed",
          liveOutput: "collecting…\n1 failed\n",
          content: [{ type: "content", content: { type: "text", text: "collecting…\n1 failed\n" } }],
          rawOutput: { exit_code: 1, duration_ms: 2500 },
        }}
        onOpenLocation={noop}
      />,
    );
    expect(screen.getByRole("button", { name: /Ran npm test.*exit 1 · 2\.5s/ })).toBeInTheDocument();
    // A failed command stays open.
    expect(screen.getByLabelText("Output of npm test")).toHaveTextContent("1 failed");
  });
});

describe("grouped timeline", () => {
  it("folds a run of steps between messages into one summary line", async () => {
    const user = userEvent.setup();
    const timeline: TimelineEntry[] = [
      { kind: "user", id: "u", text: "Fix it" },
      { kind: "thought", id: "th", text: "Look at both files first.\nThen run tests." },
      readA,
      readB,
      tests,
      edit,
      { kind: "assistant", id: "a", text: "Done." },
    ];
    const rows = groupTimeline(timeline, false);
    expect(rows.map((r) => r.kind)).toEqual(["entry", "group", "entry"]);
    const group = rows[1];
    if (group.kind !== "group") throw new Error("expected a group");

    render(<ActivityGroup steps={group.steps} live={false} onOpenLocation={noop} />);
    const summary = screen.getByRole("button", {
      name: /Read 2 files, ran 1 command, edited app\.py \+3 −2/,
    });
    expect(summary).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("button", { name: /Read src\/a\.py/ })).not.toBeInTheDocument();

    await user.click(summary);
    expect(screen.getByRole("button", { name: /Read src\/a\.py/ })).toBeInTheDocument();
    // Reasoning is one dim line until opened.
    const note = screen.getByRole("button", { name: "Show reasoning note" });
    expect(note).toHaveTextContent("Look at both files first.");
    expect(note).not.toHaveTextContent("Then run tests.");
    await user.click(note);
    expect(screen.getByText(/Then run tests\./)).toBeInTheDocument();
  });

  it("keeps the step the agent is working on open, and counts failures", () => {
    const failing = { ...tests, id: "f", toolCallId: "f", status: "failed" as const };
    const rows = groupTimeline([{ kind: "user", id: "u", text: "go" }, readA, failing], true);
    const group = rows[1];
    if (group.kind !== "group") throw new Error("expected a group");
    expect(group.live).toBe(true);
    render(<ActivityGroup steps={group.steps} live onOpenLocation={noop} />);
    expect(screen.getByRole("button", { name: /1 failed/ })).toHaveAttribute("aria-expanded", "true");
  });

  it("leaves a single step as a plain card", () => {
    const rows = groupTimeline([{ kind: "user", id: "u", text: "go" }, edit], false);
    expect(rows.map((r) => r.kind)).toEqual(["entry", "entry"]);
  });

  it("fits a 40-step turn on one line", () => {
    const steps = Array.from({ length: 40 }, (_, i) =>
      tool({ id: `s${i}`, toolCallId: `s${i}`, title: "read_file", toolKind: "read", rawInput: { path: `f${i}.py` } }),
    );
    const rows = groupTimeline([{ kind: "user", id: "u", text: "go" }, ...steps], false);
    expect(rows).toHaveLength(2);
    expect(summarizeSteps(steps)).toBe("Read 40 files");
  });
});

describe("lineDiff", () => {
  it("counts added and removed lines and separate hunks", () => {
    const result = lineDiff("a\nb\nc\n", "a\nB\nc\nd\n");
    expect(result.added).toBe(2);
    expect(result.removed).toBe(1);
    expect(result.hunks).toBe(2);
  });

  it("treats a new file as all additions", () => {
    expect(lineDiff(null, "x\ny\n")).toMatchObject({ added: 2, removed: 0, hunks: 1 });
  });
});

describe("useAcpSession live output", () => {
  it("appends output deltas to the running call and keeps the final result", async () => {
    let emit: (sessionId: string, update: SessionUpdate) => void = () => {};
    const acp = {
      setReadFileHandler: vi.fn(),
      getConnectionState: () => "disconnected",
      onSessionUpdate: (cb: typeof emit) => {
        emit = cb;
        return () => {};
      },
      onPermissionRequest: () => () => {},
      onConnectionChange: () => () => {},
      loadSession: async () => ({ configOptions: [] }),
    } as unknown as ACPTransport;
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.selectSession("s"));
    const delta = (text: string): SessionUpdate => ({
      sessionUpdate: "tool_call_update",
      toolCallId: "call-1",
      content: [{ type: "content", content: { type: "text", text } }],
      _meta: { agentForge: { outputDelta: true } },
    });
    act(() => {
      emit("s", {
        sessionUpdate: "tool_call",
        toolCallId: "call-1",
        title: "run_shell",
        kind: "execute",
        status: "in_progress",
        rawInput: { command: "make" },
      });
      emit("s", delta("step 1\n"));
      emit("s", delta("step 2\n"));
    });
    const live = result.current.timeline[0] as ToolCallEntry;
    expect(live.liveOutput).toBe("step 1\nstep 2\n");
    expect(live.status).toBe("in_progress");
    expect(live.startedAt).toEqual(expect.any(Number));

    act(() => {
      emit("s", {
        sessionUpdate: "tool_call_update",
        toolCallId: "call-1",
        status: "completed",
        content: [{ type: "content", content: { type: "text", text: "step 1\nstep 2\n" } }],
        rawOutput: { exit_code: 0, duration_ms: 40 },
      });
    });
    const done = result.current.timeline[0] as ToolCallEntry;
    expect(done.status).toBe("completed");
    expect(done.content).toHaveLength(1);
  });

  it("keeps streaming a session that is not on screen", async () => {
    let emit: (sessionId: string, update: SessionUpdate) => void = () => {};
    const acp = {
      setReadFileHandler: vi.fn(),
      getConnectionState: () => "disconnected",
      onSessionUpdate: (cb: typeof emit) => {
        emit = cb;
        return () => {};
      },
      onPermissionRequest: () => () => {},
      onConnectionChange: () => () => {},
      loadSession: vi.fn(async () => ({ configOptions: [] })),
    } as unknown as ACPTransport;
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.selectSession("a"));
    await act(() => result.current.selectSession("b"));
    act(() => {
      emit("a", { sessionUpdate: "agent_message_chunk", content: { type: "text", text: "from a" } });
      emit("b", { sessionUpdate: "agent_message_chunk", content: { type: "text", text: "from b" } });
    });
    expect(result.current.timeline).toEqual([expect.objectContaining({ kind: "assistant", text: "from b" })]);
    // Switching back shows what streamed meanwhile, without replaying the session.
    await act(() => result.current.selectSession("a"));
    expect(result.current.timeline).toEqual([expect.objectContaining({ kind: "assistant", text: "from a" })]);
    expect(acp.loadSession).toHaveBeenCalledTimes(2);
  });
});

describe("reopened chats", () => {
  it("shows each turn's kept receipt and error card from the replay (#561)", async () => {
    let emit: (sessionId: string, update: SessionUpdate) => void = () => {};
    const acp = {
      setReadFileHandler: vi.fn(),
      getConnectionState: () => "disconnected",
      onSessionUpdate: (cb: typeof emit) => {
        emit = cb;
        return () => {};
      },
      onPermissionRequest: () => () => {},
      onConnectionChange: () => () => {},
      loadSession: vi.fn(async () => ({ configOptions: [] })),
    } as unknown as ACPTransport;
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.selectSession("s"));
    act(() => {
      emit("s", { sessionUpdate: "user_message_chunk", content: { type: "text", text: "Write a scanner" } });
      emit("s", {
        sessionUpdate: "agent_message_chunk",
        content: { type: "text", text: "" },
        _meta: {
          agentForge: {
            error: {
              code: "refused",
              title: "The model declined this request",
              cause: "Rephrase it.",
              actions: [{ id: "retry", label: "Try again" }],
              detail: "",
            },
          },
        },
      });
    });
    expect(result.current.timeline).toEqual([
      expect.objectContaining({ kind: "user", text: "Write a scanner" }),
      expect.objectContaining({
        kind: "error",
        prompt: "Write a scanner",
        error: expect.objectContaining({ code: "refused" }),
      }),
    ]);
    // The Verify pill shows the replayed turn's outcome, not "idle" (#713).
    expect(result.current.verification.status).toBe("failed");
  });
});

describe("iteration ticks", () => {
  it("drops the loop's iteration markers from the timeline", () => {
    const rows = groupTimeline(
      [
        { kind: "user", id: "u", text: "go" },
        { kind: "thought", id: "t1", text: "Iteration 1/25" },
        readA,
        { kind: "thought", id: "t2", text: "Iteration 2/25Check b next." },
        readB,
      ],
      false,
    );
    const group = rows[1];
    if (group.kind !== "group") throw new Error("expected a group");
    expect(group.steps.map((s) => (s.kind === "thought" ? s.text : s.id))).toEqual([
      "r1",
      "Check b next.",
      "r2",
    ]);
  });
});
