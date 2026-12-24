import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useAcpSession } from "../hooks/useAcpSession";
import type { ACPTransport, SessionInfo, SessionUpdate, TurnNotice } from "../types/acp";

/** A bridge another window or teammate is also connected to. */
function sharedBridge(turnRunning = false) {
  let push: (sessionId: string, update: SessionUpdate) => void = () => {};
  let turn: (notice: TurnNotice) => void = () => {};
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
      _meta: { agentForge: { stream: { epoch: "e", seq: 4, turnRunning } } },
    })),
    sendPrompt: vi.fn(async () => ({ stopReason: "end_turn" })),
    setReadFileHandler: vi.fn(),
    onSessionUpdate: (fn: typeof push) => ((push = fn), off),
    onTurn: (fn: typeof turn) => ((turn = fn), off),
    onPermissionRequest: () => off,
    onConnectionChange: () => off,
  };
  return {
    acp: acp as unknown as ACPTransport,
    update: (u: SessionUpdate) => push("s1", u),
    turn: (notice: Omit<TurnNotice, "sessionId">) => turn({ sessionId: "s1", ...notice }),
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
});
