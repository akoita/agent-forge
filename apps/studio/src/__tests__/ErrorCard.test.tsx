import { act, render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ErrorCard } from "../components/ErrorCard";
import { useAcpSession } from "../hooks/useAcpSession";
import { AcpRequestError } from "../services/acpClient";
import type { ACPTransport, SessionConfigOption } from "../types/acp";
import { parseAgentError } from "../utils/agentError";

const quota = {
  agentForge: {
    error: {
      code: "quota_exhausted",
      title: "The model's quota is used up",
      cause: "The provider refused the request until the quota resets.",
      actions: [
        { id: "switch_model", label: "Choose another model" },
        { id: "retry", label: "Try again" },
      ],
      detail: "Gemini quota exhausted: You exceeded your current quota.",
      runId: "run-9",
      journal: { path: "/home/u/.agent-forge/runs/run-9/journal.jsonl", seq: 14 },
    },
  },
};

const models: SessionConfigOption[] = [
  {
    id: "model",
    name: "Model",
    type: "select",
    currentValue: "gemini-4-neon",
    options: [
      { value: "gemini-4-neon", name: "gemini-4-neon" },
      { value: "gemini-4-hydrogen", name: "gemini-4-hydrogen" },
    ],
  },
];

describe("error card", () => {
  it("shows what happened, why, and the journal entry", () => {
    render(
      <ErrorCard
        error={parseAgentError(quota)!}
        configOptions={models}
        onRetry={vi.fn()}
        onNewSession={vi.fn()}
        onChangeConfig={vi.fn()}
      />,
    );
    const card = screen.getByRole("alert", { name: "The model's quota is used up" });
    expect(card).toHaveTextContent("The provider refused the request until the quota resets.");
    expect(card).toHaveTextContent("Run run-9, journal entry #14");
    expect(card).not.toHaveTextContent("--model");
  });

  it("switches the model in place and retries the prompt", async () => {
    const user = userEvent.setup();
    const onChangeConfig = vi.fn();
    const onRetry = vi.fn();
    render(
      <ErrorCard
        error={parseAgentError(quota)!}
        configOptions={models}
        onRetry={onRetry}
        onNewSession={vi.fn()}
        onChangeConfig={onChangeConfig}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Choose another model" }));
    await user.selectOptions(screen.getByLabelText(/Model for the next turn/), "gemini-4-hydrogen");
    expect(onChangeConfig).toHaveBeenCalledWith("model", "gemini-4-hydrogen");
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(onRetry).toHaveBeenCalled();
  });

  it("hides actions Studio cannot take", () => {
    render(
      <ErrorCard
        error={parseAgentError(quota)!}
        configOptions={[]}
        onNewSession={vi.fn()}
        onChangeConfig={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: "Choose another model" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  });
});

function transport(sendPrompt: ReturnType<typeof vi.fn>): ACPTransport {
  return {
    setReadFileHandler: vi.fn(),
    getConnectionState: () => "connected",
    onSessionUpdate: () => () => {},
    onPermissionRequest: () => () => {},
    onConnectionChange: () => () => {},
    connect: vi.fn().mockResolvedValue(undefined),
    initialize: vi.fn().mockResolvedValue({ agentCapabilities: {} }),
    listSessions: vi.fn().mockResolvedValue({ sessions: [] }),
    newSession: vi.fn().mockResolvedValue({ sessionId: "s", configOptions: [] }),
    sendPrompt,
  } as unknown as ACPTransport;
}

describe("useAcpSession errors", () => {
  it.each([
    ["a failed run", vi.fn().mockResolvedValue({ stopReason: "end_turn", _meta: quota })],
    ["a failed request", vi.fn().mockRejectedValue(new AcpRequestError("quota", quota))],
  ])("turns %s into an error card", async (_label, sendPrompt) => {
    const { result } = renderHook(() => useAcpSession({ acp: transport(sendPrompt) }));
    await act(async () => {
      await result.current.startSessionFlow("/ws");
    });
    await act(async () => {
      await result.current.submitPrompt("fix it");
    });
    const last = result.current.timeline.at(-1);
    expect(last?.kind).toBe("error");
    expect(last?.kind === "error" ? last.prompt : "").toBe("fix it");
    expect(result.current.agentError).toBe("");
    expect(result.current.verification.status).toBe("failed");
  });

  it("keeps the banner for an error the agent did not describe", async () => {
    const { result } = renderHook(() =>
      useAcpSession({ acp: transport(vi.fn().mockRejectedValue(new Error("socket closed"))) }),
    );
    await act(async () => {
      await result.current.startSessionFlow("/ws");
    });
    await act(async () => {
      await result.current.submitPrompt("go");
    });
    expect(result.current.agentError).toBe("socket closed");
  });
});

describe("missing key", () => {
  it("opens the key dialog from the card", async () => {
    const user = userEvent.setup();
    const onAddKey = vi.fn();
    const missing = {
      agentForge: {
        error: {
          code: "missing_key",
          title: "No API key is set for this provider",
          cause: "Add a key in Studio, or set ANTHROPIC_API_KEY where Studio starts and restart it.",
          actions: [{ id: "add_key", label: "Add an API key" }],
          detail: "",
        },
      },
    };
    const { rerender } = render(
      <ErrorCard
        error={parseAgentError(missing)!}
        configOptions={[]}
        onNewSession={vi.fn()}
        onChangeConfig={vi.fn()}
        onAddKey={onAddKey}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Add an API key" }));
    expect(onAddKey).toHaveBeenCalled();
    rerender(
      <ErrorCard error={parseAgentError(missing)!} configOptions={[]} onNewSession={vi.fn()} onChangeConfig={vi.fn()} />,
    );
    expect(screen.queryByRole("button", { name: "Add an API key" })).not.toBeInTheDocument();
  });
});

describe("missing sandbox image", () => {
  const missing = {
    agentForge: {
      error: {
        code: "sandbox_image",
        title: "The sandbox image is missing",
        cause: "This project needs `agent-forge-sandbox:node`, and Docker does not have it.",
        actions: [
          { id: "build_image", label: "Build the sandbox image" },
          { id: "retry", label: "Try again" },
        ],
        detail: "No such image: agent-forge-sandbox:node",
        image: "agent-forge-sandbox:node",
      },
    },
  };
  const base = {
    image: "agent-forge-sandbox:node",
    present: false,
    buildable: true,
    error: "",
    log: [] as string[],
    elapsedSeconds: 1,
  };

  it("hides the build button when the bridge cannot build", () => {
    render(
      <ErrorCard
        error={parseAgentError(missing)!}
        configOptions={[]}
        onRetry={vi.fn()}
        onNewSession={vi.fn()}
        onChangeConfig={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: "Build the sandbox image" })).toBeNull();
  });

  it("builds the image, shows progress, then tries the turn again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const onRetry = vi.fn();
    const statuses = [
      { ...base, state: "idle", step: 0, totalSteps: 0, current: "" },
      { ...base, state: "building", step: 2, totalSteps: 5, current: "RUN apt-get update" },
      { ...base, state: "done", present: true, step: 5, totalSteps: 5, current: "USER agent", elapsedSeconds: 84 },
    ];
    const client = {
      getSandboxImage: vi.fn(async () => statuses.shift()!),
      buildSandboxImage: vi.fn(async () => ({ ...base, state: "building" as const, step: 0, totalSteps: 0, current: "" })),
    };
    render(
      <ErrorCard
        error={parseAgentError(missing)!}
        configOptions={[]}
        onRetry={onRetry}
        onNewSession={vi.fn()}
        onChangeConfig={vi.fn()}
        sandboxImages={client as never}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Build the sandbox image" }));
    expect(client.buildSandboxImage).toHaveBeenCalledWith("agent-forge-sandbox:node");
    expect(screen.queryByRole("button", { name: "Build the sandbox image" })).toBeNull();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1100);
    });
    expect(screen.getByText(/step 2 of 5/)).toBeTruthy();
    expect(screen.getByText("RUN apt-get update")).toBeTruthy();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1100);
    });
    expect(screen.getByText(/in 84 s/)).toBeTruthy();
    expect(onRetry).toHaveBeenCalledTimes(1);
    // The solved card collapses to a one-line note.
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("status").textContent).toContain("Built agent-forge-sandbox:node in 84 s");
    expect(screen.queryByText("The sandbox image is missing")).toBeNull();
    vi.useRealTimers();
  });

  it("says Downloaded when the image came from the registry", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const statuses = [
      { ...base, state: "idle", step: 0, totalSteps: 0, current: "" },
      { ...base, state: "done", present: true, source: "pull", step: 0, totalSteps: 0, current: "", elapsedSeconds: 31 },
    ];
    const client = {
      getSandboxImage: vi.fn(async () => statuses.shift()!),
      buildSandboxImage: vi.fn(async () => ({ ...base, state: "building" as const, source: "pull", step: 0, totalSteps: 0, current: "" })),
    };
    render(
      <ErrorCard
        error={parseAgentError(missing)!}
        configOptions={[]}
        onRetry={vi.fn()}
        onNewSession={vi.fn()}
        onChangeConfig={vi.fn()}
        sandboxImages={client as never}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Build the sandbox image" }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1100);
    });
    expect(screen.getByRole("status").textContent).toContain("Downloaded agent-forge-sandbox:node in 31 s");
    vi.useRealTimers();
  });
});
