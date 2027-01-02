import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { AgentPanelProps } from "../components/AgentPanel";
import { ChatPanel } from "../components/ChatPanel";
import { useAcpSession, type TimelineEntry } from "../hooks/useAcpSession";
import type { ACPTransport, SessionInfo, SessionRole, SessionUpdate } from "../types/acp";
import { turnMarks } from "../utils/turns";

const choice = (value: string) => ({ value, name: value });
const OPTIONS: AgentPanelProps["configOptions"] = [
  { id: "model", name: "Model", type: "select", currentValue: "m1", options: [choice("m1")] },
  { id: "access", name: "Access", type: "select", currentValue: "auto", options: [choice("auto")] },
];
const RECEIPT = { files: [], commands: [], verification: null, tokens: { prompt: 30, completion: 10, total: 40 }, costUsd: 0, durationMs: 1 };
const MIXED = [
  { kind: "user", id: "u1", text: "Add a total", role: "agent" },
  { kind: "assistant", id: "a1", text: "Added." },
  { kind: "user", id: "u2", text: "Split the exports", role: "supervisor" },
  {
    kind: "tool", id: "t1", toolCallId: "c1", title: "start_thread", toolKind: "other",
    status: "completed", content: [], locations: [],
  },
  { kind: "assistant", id: "a2", text: "Started." },
  { kind: "receipt", id: "r2", receipt: RECEIPT },
] as unknown as TimelineEntry[];

function Chat({ onSend, ...over }: Partial<AgentPanelProps> & { onSend?: AgentPanelProps["onSendPrompt"] }) {
  const [role, setRole] = useState<SessionRole>("agent");
  return (
    <ChatPanel
      chat={{
        connected: true,
        connectionState: "connected",
        sessions: [],
        activeSessionId: "s1",
        configOptions: OPTIONS,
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
        onSendPrompt: onSend ?? vi.fn(),
        onCancelTurn: vi.fn(),
        onRespondPermission: vi.fn(),
        onOpenLocation: vi.fn(),
        turnRole: role,
        onTurnRoleChange: setRole,
        ...over,
      }}
      threads={[]}
      counts={{}}
      settings={null}
      selectedThreadId={null}
      threadDetail={null}
      busy={false}
      modelLabel=""
      onSelectThread={vi.fn()}
      onMessageThread={vi.fn()}
    />
  );
}

describe("one chat, two agents", () => {
  it("points from the empty Agent chat to the Super-Agent, and hands over in one click", async () => {
    const user = userEvent.setup();
    render(<Chat />);
    await user.click(screen.getByRole("button", { name: "Hand them to the Super-Agent" }));
    expect(screen.getByText("Improve three things at once")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hand them to the Super-Agent" })).not.toBeInTheDocument();
  });

  it("keeps the draft when you switch, and sends it to the agent you picked", async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    render(<Chat onSend={onSend} />);
    const box = screen.getByRole("textbox", { name: /prompt/i });
    await user.type(box, "Export to CSV");
    const pick = within(screen.getByRole("group", { name: "Who takes this message" }));
    expect(pick.getByRole("button", { name: "Agent" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("combobox", { name: "Access" })).toBeInTheDocument();

    await user.click(pick.getByRole("button", { name: "Super-Agent" }));
    expect(box).toHaveValue("Export to CSV");
    expect(onSend).not.toHaveBeenCalled();
    // Your folder's access level says nothing about threads.
    expect(screen.queryByRole("combobox", { name: "Access" })).not.toBeInTheDocument();

    await user.type(box, "{Enter}");
    expect(onSend).toHaveBeenCalledWith("Export to CSV", [], [], "supervisor");
  });

  it("sends a queued message to the agent it was written for", async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    const { rerender } = render(<Chat onSend={onSend} promptRunning />);
    await user.click(screen.getByRole("button", { name: "Super-Agent" }));
    await user.type(screen.getByRole("textbox", { name: /prompt/i }), "Write the docs{Enter}");
    await user.click(screen.getByRole("button", { name: "Agent" }));
    rerender(<Chat onSend={onSend} promptRunning={false} />);
    await waitFor(() => expect(onSend).toHaveBeenCalledWith("Write the docs", [], [], "supervisor"));
  });

  it("says who took each turn once both have, and leaves an Agent-only chat unmarked", () => {
    const { rerender } = render(<Chat timeline={MIXED} />);
    const roles = () => [...document.querySelectorAll(".turn-role")].map((el) => el.textContent);
    expect(roles()).toEqual(["Agent", "Super-Agent"]);
    rerender(<Chat timeline={MIXED.slice(0, 2)} />);
    expect(roles()).toEqual([]);
  });

  it("says what a Super-Agent reply cost, without a receipt card (#770)", () => {
    render(<Chat timeline={MIXED} />);
    expect(screen.getAllByText(/^This reply: 40 tokens · /)).toHaveLength(1);
  });

  it("marks a turn that started threads on the proof trail, whatever its own receipt says", () => {
    expect(turnMarks(MIXED, { running: false, waiting: false }).map((m) => m.proof)).toEqual(["talk", "threads"]);
  });
});

function transport(sessions: SessionInfo[]) {
  let push: (sessionId: string, update: SessionUpdate) => void = () => {};
  const off = () => {};
  const acp = {
    getConnectionState: () => "connected",
    connect: vi.fn(async () => {}),
    disconnect: vi.fn(),
    initialize: vi.fn(async () => ({ protocolVersion: 1, agentCapabilities: {} })),
    listSessions: vi.fn(async () => ({ sessions })),
    newSession: vi.fn(async () => ({ sessionId: "new", configOptions: [] })),
    loadSession: vi.fn(async () => ({ configOptions: [] })),
    sendPrompt: vi.fn(async () => ({ stopReason: "end_turn" })),
    setReadFileHandler: vi.fn(),
    onSessionUpdate: (fn: typeof push) => ((push = fn), off),
    onPermissionRequest: () => off,
    onConnectionChange: () => off,
  };
  return { acp: acp as unknown as ACPTransport, sendPrompt: acp.sendPrompt, update: (id: string, u: SessionUpdate) => push(id, u) };
}
const info = (sessionId: string, role: SessionRole, turnCount: number): SessionInfo => ({
  sessionId, cwd: "/repo", title: sessionId, _meta: { role, turnCount },
});
const said = (text: string, role?: SessionRole): SessionUpdate => ({
  sessionUpdate: "user_message_chunk",
  content: { type: "text", text },
  ...(role ? { _meta: { agentForge: { role } } } : {}),
});

describe("who takes the next message", () => {
  it("starts on the Agent, keeps your pick, and names the agent to the bridge only when it differs", async () => {
    const { acp, sendPrompt } = transport([info("s1", "agent", 0)]);
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.startSessionFlow("/repo"));
    expect(result.current.turnRole).toBe("agent");
    await act(async () => void (await result.current.submitPrompt("one")));
    expect(sendPrompt).toHaveBeenLastCalledWith("s1", "one");

    act(() => result.current.setTurnRole("supervisor"));
    await act(async () => void (await result.current.submitPrompt("two", [], { role: "supervisor" })));
    expect(sendPrompt).toHaveBeenLastCalledWith("s1", "two", [], { role: "supervisor" });
    // An action such as "Fix this" goes to the Agent and leaves your pick alone.
    await act(async () => void (await result.current.submitPrompt("three")));
    expect(result.current.turnRole).toBe("supervisor");
  });

  it("opens an older Super-Agent chat with the switch on Super-Agent, and hides the empty ones", async () => {
    const { acp, sendPrompt, update } = transport([info("empty", "supervisor", 0), info("old", "supervisor", 2)]);
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.startSessionFlow("/repo"));
    expect(result.current.sessions.map((s) => s.sessionId)).toEqual(["old"]);
    act(() => update("old", said("Split it")));
    expect(result.current.turnRole).toBe("supervisor");
    expect(result.current.timeline[0]).toMatchObject({ role: "supervisor" });

    await act(async () => void (await result.current.submitPrompt("Rename it", [], { role: "agent" })));
    expect(sendPrompt).toHaveBeenLastCalledWith("old", "Rename it", [], { role: "agent" });
    expect(result.current.turnRole).toBe("agent");
  });

  it("shows a session's new name as soon as the agent sends it", async () => {
    const { acp, update } = transport([info("s1", "agent", 0), info("s2", "agent", 1)]);
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.startSessionFlow("/repo"));
    const other = result.current.sessions[1].title;
    act(() => update("s1", { sessionUpdate: "session_info_update", title: "Fix login redirect loop" }));
    expect(result.current.sessions.map((s) => s.title)).toEqual(["Fix login redirect loop", other]);
  });

  it("reopens a mixed chat on the agent that took the last turn", async () => {
    const { acp, update } = transport([info("s1", "agent", 2)]);
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.startSessionFlow("/repo"));
    act(() => {
      update("s1", said("Add a total"));
      update("s1", { sessionUpdate: "agent_message_chunk", content: { type: "text", text: "Done." } });
      update("s1", said("Split the exports", "supervisor"));
    });
    expect(result.current.turnRole).toBe("supervisor");
  });
});

describe("the open chat's status", () => {
  it("is running whenever that chat works, also after you leave it and come back", async () => {
    const { acp, sendPrompt } = transport([info("s1", "agent", 1), info("s2", "agent", 1)]);
    let finish: (value: { stopReason: string }) => void = () => undefined;
    sendPrompt.mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.startSessionFlow("/repo"));
    await act(() => result.current.selectSession("s1"));

    let turn: Promise<unknown> = Promise.resolve();
    act(() => void (turn = result.current.submitPrompt("one")));
    expect(result.current.verification.status).toBe("running");
    await act(() => result.current.selectSession("s2"));
    expect(result.current.verification.status).toBe("idle");
    await act(() => result.current.selectSession("s1"));
    expect(result.current.verification.status).toBe("running");

    await act(async () => {
      finish({ stopReason: "end_turn" });
      await turn;
    });
    expect(result.current.verification.status).toBe("idle");
  });
});
