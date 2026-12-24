import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useAcpSession } from "../hooks/useAcpSession";
import type {
  ACPTransport,
  ApprovalSettled,
  PermissionRequest,
  PresenceNotice,
  SessionInfo,
  SessionUpdate,
  TurnNotice,
} from "../types/acp";

/** A bridge another window or teammate is also connected to. */
function sharedBridge(turnRunning = false) {
  let push: (sessionId: string, update: SessionUpdate) => void = () => {};
  let turn: (notice: TurnNotice) => void = () => {};
  let presence: (notice: PresenceNotice) => void = () => {};
  let ask: (request: PermissionRequest) => void = () => {};
  let settle: (notice: ApprovalSettled) => void = () => {};
  const takeOver = vi.fn(async () => ({ driver: "me" }));
  const off = () => {};
  const session: SessionInfo = { sessionId: "s1", cwd: "/repo", title: "s1", _meta: { role: "agent", turnCount: 1 } };
  const acp = {
    getConnectionState: () => "connected",
    connect: vi.fn(async () => {}),
    disconnect: vi.fn(),
    initialize: vi.fn(async () => ({ protocolVersion: 1, agentCapabilities: {} })),
    listSessions: vi.fn(async () => ({ sessions: [session] })),
    newSession: vi.fn(async () => ({ sessionId: "new", configOptions: [] })),
    loadSession: vi.fn(async () => ({
      configOptions: [],
      _meta: { agentForge: { stream: { epoch: "e", seq: 4, turnRunning, connectionId: "me" } } },
    })),
    sendPrompt: vi.fn(async () => ({ stopReason: "end_turn" })),
    setReadFileHandler: vi.fn(),
    onSessionUpdate: (fn: typeof push) => ((push = fn), off),
    onTurn: (fn: typeof turn) => ((turn = fn), off),
    onPresence: (fn: typeof presence) => ((presence = fn), off),
    takeOver,
    onPermissionRequest: (fn: typeof ask) => ((ask = fn), off),
    onApprovalSettled: (fn: typeof settle) => ((settle = fn), off),
    onConnectionChange: () => off,
  };
  return {
    acp: acp as unknown as ACPTransport,
    update: (u: SessionUpdate) => push("s1", u),
    turn: (notice: Omit<TurnNotice, "sessionId">) => turn({ sessionId: "s1", ...notice }),
    takeOver,
    /** The bridge says who is in the chat: this window ("me") and maybe another, and who drives. */
    ask: (toolCallId: string) =>
      ask({ requestId: 1, sessionId: "s1", toolCall: { toolCallId, title: "run_shell", kind: "execute" }, options: [] }),
    settle: (toolCallId: string) => settle({ sessionId: "s1", toolCallId, outcome: "approved", by: [] }),
    /** The bridge names people the owner invited: this window is Cy, a viewer. */
    invited: () =>
      presence({
        sessionId: "s1",
        driver: "them",
        participants: [
          { id: "them", name: "Studio", driving: true, role: "owner" },
          { id: "me", name: "Cy", driving: false, role: "viewer" },
        ],
      }),
    here: (driver: string | null, other = true) =>
      presence({
        sessionId: "s1",
        driver,
        participants: [
          { id: "me", name: "", driving: driver === "me" },
          ...(other ? [{ id: "them", name: "", driving: driver === "them" }] : []),
        ],
      }),
  };
}

describe("a session someone else is also in", () => {
  it("shows their prompt, the agent working, and the turn's receipt when it ends", async () => {
    const { acp, update, turn } = sharedBridge();
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.startSessionFlow("/repo"));
    expect(result.current.promptRunning).toBe(false);

    act(() => {
      update({ sessionUpdate: "user_message_chunk", content: { type: "text", text: "Rename it" } });
      turn({ state: "started" });
    });
    expect(result.current.promptRunning).toBe(true);
    expect(result.current.timeline.at(-1)).toMatchObject({ kind: "user", text: "Rename it" });

    const receipt = { files: [], commands: [], verification: null, tokens: 3, costUsd: 0, durationMs: 5 };
    act(() => turn({ state: "ended", stopReason: "end_turn", _meta: { agentForge: { receipt } } }));
    expect(result.current.promptRunning).toBe(false);
    expect(result.current.timeline.at(-1)).toMatchObject({ kind: "receipt" });
  });

  it("opens as working when their turn is already running", async () => {
    const { acp } = sharedBridge(true);
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.startSessionFlow("/repo"));
    expect(result.current.promptRunning).toBe(true);
  });

  it("says who else is here and who drives, and takes over on request", async () => {
    const { acp, here, takeOver } = sharedBridge();
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.startSessionFlow("/repo"));
    expect(result.current.presence).toBeNull();

    act(() => here("me", false));
    expect(result.current.presence).toBeNull(); // alone: nothing to show
    act(() => here("them"));
    expect(result.current.presence).toEqual({ others: 1, driving: false, taken: true });
    act(() => here(null));
    expect(result.current.presence).toEqual({ others: 1, driving: false, taken: false });

    await act(() => result.current.takeOver());
    expect(takeOver).toHaveBeenCalledWith("s1");
    act(() => here("me"));
    expect(result.current.presence).toEqual({ others: 1, driving: true, taken: false });
  });

  it("names the invited people and knows this window only watches", async () => {
    const { acp, invited } = sharedBridge();
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.startSessionFlow("/repo"));
    act(() => invited());
    expect(result.current.presence).toEqual({
      others: 1,
      driving: false,
      taken: true,
      who: ["Studio (owner)"],
      role: "viewer",
    });
  });

  it("sends nothing from a viewer's window", async () => {
    const { acp } = sharedBridge();
    const bridge = acp as unknown as { initialize: () => Promise<unknown>; sendPrompt: unknown };
    const sendPrompt = vi.fn();
    bridge.sendPrompt = sendPrompt;
    bridge.initialize = async () => ({
      protocolVersion: 1,
      agentCapabilities: {},
      _meta: { agentForge: { person: { name: "Cy", role: "viewer" } } },
    });
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.startSessionFlow("/repo"));
    expect(result.current.watching).toBe(true);

    await act(() => result.current.submitPrompt("let me in"));
    expect(sendPrompt).not.toHaveBeenCalled();
    expect(result.current.timeline).toEqual([]);
    expect(result.current.agentError).toMatch(/viewer cannot send/);
  });

  it("drops an approval card that someone else answered", async () => {
    const { acp, ask, settle } = sharedBridge();
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(() => result.current.startSessionFlow("/repo"));
    act(() => ask("perm_1"));
    expect(result.current.pendingPermission?.toolCall.toolCallId).toBe("perm_1");
    act(() => settle("another_card"));
    expect(result.current.pendingPermission).not.toBeNull();
    act(() => settle("perm_1"));
    expect(result.current.pendingPermission).toBeNull();
  });
});
