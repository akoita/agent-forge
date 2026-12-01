import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ModelHealthNotice } from "../components/ModelHealthNotice";
import { WelcomeScreen } from "../components/WelcomeScreen";
import { useAcpSession } from "../hooks/useAcpSession";
import type { ACPTransport, ModelCheckResult, SessionConfigOption } from "../types/acp";
import { parseAgentError } from "../utils/agentError";

const models: SessionConfigOption[] = [
  {
    id: "model",
    name: "Model",
    type: "select",
    currentValue: "claude-haiku-5-5",
    options: [{ value: "claude-haiku-5-5", name: "claude-haiku-5-5" }],
  },
  {
    id: "provider",
    name: "Provider",
    type: "select",
    currentValue: "anthropic",
    options: [
      { value: "anthropic", name: "anthropic" },
      { value: "gemini", name: "gemini" },
    ],
  },
];

const badKey = {
  code: "invalid_key",
  title: "The provider rejected the API key",
  cause: "Check ANTHROPIC_API_KEY: it is missing, mistyped or revoked.",
  actions: [
    { id: "switch_provider", label: "Choose another provider" },
    { id: "retry", label: "Try again" },
  ],
  detail: "Anthropic authentication failed (HTTP 401).",
};

function transport(checkModel: (id: string) => Promise<ModelCheckResult>, sendPrompt = vi.fn()) {
  return {
    setReadFileHandler: vi.fn(),
    getConnectionState: () => "connected",
    onSessionUpdate: () => () => {},
    onPermissionRequest: () => () => {},
    onConnectionChange: () => () => {},
    connect: vi.fn().mockResolvedValue(undefined),
    initialize: vi.fn().mockResolvedValue({ agentCapabilities: {} }),
    listSessions: vi.fn().mockResolvedValue({ sessions: [] }),
    newSession: vi.fn().mockResolvedValue({ sessionId: "s", configOptions: models }),
    sendPrompt,
    checkModel: vi.fn(checkModel),
  } as unknown as ACPTransport;
}

describe("model check before the first prompt", () => {
  it("reports a rejected key as soon as the session starts", async () => {
    const acp = transport(async () => ({
      provider: "anthropic",
      model: "claude-haiku-5-5",
      status: "error",
      error: badKey,
    }));
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(async () => {
      await result.current.startSessionFlow("/ws");
    });
    await waitFor(() => expect(result.current.modelHealth.status).toBe("error"));
    expect(acp.checkModel).toHaveBeenCalledWith("s");
    const health = result.current.modelHealth;
    expect(health.status === "error" ? health.error.code : "").toBe("invalid_key");
  });

  it("marks a model that answered as ready, and checks again on request", async () => {
    const acp = transport(async () => ({ provider: "anthropic", model: "claude-haiku-5-5", status: "ok" }));
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(async () => {
      await result.current.startSessionFlow("/ws");
    });
    await waitFor(() => expect(result.current.modelHealth.status).toBe("ok"));
    act(() => result.current.recheckModel());
    await waitFor(() => expect(acp.checkModel).toHaveBeenCalledTimes(2));
  });

  it("sends a dry run with the agent-forge flag", async () => {
    const sendPrompt = vi.fn().mockResolvedValue({ stopReason: "end_turn" });
    const acp = transport(async () => ({ provider: "anthropic", model: "m", status: "ok" }), sendPrompt);
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(async () => {
      await result.current.startSessionFlow("/ws");
    });
    await act(async () => {
      await result.current.submitPrompt("Show me around", [], { dryRun: true });
    });
    expect(sendPrompt).toHaveBeenCalledWith("s", "Show me around", [], { dryRun: true });
  });

  it("offers fixes, a recheck and a dry run in the panel", async () => {
    const user = userEvent.setup();
    const onRecheck = vi.fn();
    const onDryRun = vi.fn();
    const onChangeConfig = vi.fn();
    render(
      <ModelHealthNotice
        health={{ status: "error", model: "claude-haiku-5-5", error: parseAgentError({ agentForge: { error: badKey } })! }}
        configOptions={models}
        onChangeConfig={onChangeConfig}
        onRecheck={onRecheck}
        onNewSession={vi.fn()}
        onDryRun={onDryRun}
      />,
    );
    expect(screen.getByRole("alert", { name: "The provider rejected the API key" })).toHaveTextContent(
      "ANTHROPIC_API_KEY",
    );
    await user.click(screen.getByRole("button", { name: "Check again" }));
    expect(onRecheck).toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Choose another provider" }));
    await user.selectOptions(screen.getByLabelText(/Provider for the next turn/), "gemini");
    expect(onChangeConfig).toHaveBeenCalledWith("provider", "gemini");
    await user.click(screen.getByRole("button", { name: "Try a dry run" }));
    expect(onDryRun).toHaveBeenCalled();
  });
});

describe("welcome screen", () => {
  it("asks to connect first", () => {
    render(
      <WelcomeScreen connected={false} connecting={false} workspaceRoot="" modelHealth={{ status: "unknown" }} />,
    );
    const current = screen.getByRole("listitem", { current: "step" });
    expect(current).toHaveTextContent("Connect to Agent Forge");
    expect(current).toHaveTextContent("agent-forge studio");
  });

  it("opens the folder picker once connected", async () => {
    const user = userEvent.setup();
    const onOpenFolder = vi.fn();
    render(
      <WelcomeScreen
        connected
        connecting={false}
        workspaceRoot=""
        modelHealth={{ status: "unknown" }}
        onOpenFolder={onOpenFolder}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Open folder" }));
    expect(onOpenFolder).toHaveBeenCalled();
  });

  it("shows a failed model check with a dry run, and a ready model with next steps", async () => {
    const user = userEvent.setup();
    const onDryRun = vi.fn();
    const { rerender } = render(
      <WelcomeScreen
        connected
        connecting={false}
        workspaceRoot="/ws"
        modelHealth={{ status: "error", model: "m", error: parseAgentError({ agentForge: { error: badKey } })! }}
        onDryRun={onDryRun}
      />,
    );
    expect(screen.getByText("The provider rejected the API key")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try a dry run without a key" }));
    expect(onDryRun).toHaveBeenCalled();

    const onFocusPrompt = vi.fn();
    rerender(
      <WelcomeScreen
        connected
        connecting={false}
        workspaceRoot="/ws"
        modelHealth={{ status: "ok", model: "claude-haiku-5-5" }}
        onDryRun={onDryRun}
        onFocusPrompt={onFocusPrompt}
      />,
    );
    expect(screen.getByRole("listitem", { current: "step" })).toHaveTextContent("Ask the agent");
    await user.click(screen.getByRole("button", { name: "Write a task" }));
    expect(onFocusPrompt).toHaveBeenCalled();
  });
});
