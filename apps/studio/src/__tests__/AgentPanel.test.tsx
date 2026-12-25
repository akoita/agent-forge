import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { AgentPanel, CONTINUE_PROMPT } from "../components/AgentPanel";
import type { TimelineEntry } from "../hooks/useAcpSession";
import type { AvailableCommand, PermissionRequest, SessionConfigOption } from "../types/acp";

describe("AgentPanel streaming markdown, tool cards, slash commands, and approvals", () => {
  it("renders streaming markdown safely, expands code-mode/subagent cards, autocompletes slash commands, and handles approval choices", async () => {
    const user = userEvent.setup();
    const onSendPrompt = vi.fn();
    const onChangeConfig = vi.fn();
    const onRespondPermission = vi.fn();
    const onOpenLocation = vi.fn();
    const onCancelTurn = vi.fn();

    const configOptions: SessionConfigOption[] = [
      {
        id: "mode",
        name: "Mode",
        type: "select",
        currentValue: "code",
        options: [
          { value: "code", name: "Code (Prompted)" },
          { value: "code_mode", name: "Code Mode" },
        ],
      },
    ];

    const availableCommands: AvailableCommand[] = [
      { name: "diff", description: "Inspect workspace Git status and diff." },
      { name: "memory", description: "Manage repo memory.", input: { hint: "list | clear" } },
    ];

    const timeline: TimelineEntry[] = [
      { kind: "user", id: "u-1", text: "Fix src/main.py" },
      {
        kind: "assistant",
        id: "a-1",
        text: "Updated [safe link](https://example.com) and blocked [xss](javascript:alert(1)).\n```python\nprint(42)\n```",
      },
      {
        kind: "tool",
        id: "t-1",
        toolCallId: "call-1",
        title: "execute_code [code-mode]",
        toolKind: "execute",
        status: "completed",
        rawInput: { code: "print('ok')" },
        content: [{ type: "diff", path: "src/main.py", oldText: "a=1", newText: "a=2" }],
        locations: [{ path: "src/main.py", line: 10 }],
      },
    ];

    const pendingPermission: PermissionRequest = {
      requestId: 99,
      sessionId: "sess_1",
      toolCall: {
        toolCallId: "perm_1",
        title: "run_shell",
        kind: "execute",
        rawInput: { command: "rm -f tmp.txt" },
      },
      options: [
        { optionId: "allow_once", name: "Allow once", kind: "allow_once" },
        { optionId: "allow_always", name: "Always allow category", kind: "allow_always" },
        { optionId: "reject_once", name: "Reject", kind: "reject_once" },
      ],
    };

    render(
      <AgentPanel
        connected
        connectionState="connected"
        sessions={[{ sessionId: "sess_1", cwd: "/tmp/repo", title: "Session 1" }]}
        activeSessionId="sess_1"
        configOptions={configOptions}
        availableCommands={availableCommands}
        planEntries={[{ content: "Patch bug", priority: "high", status: "in_progress" }]}
        timeline={timeline}
        pendingPermission={pendingPermission}
        promptRunning={false}
        agentError=""
        onDismissError={vi.fn()}
        onSelectSession={vi.fn()}
        onNewSession={vi.fn()}
        onChangeConfig={onChangeConfig}
        onSendPrompt={onSendPrompt}
        onCancelTurn={onCancelTurn}
        onRespondPermission={onRespondPermission}
        onOpenLocation={onOpenLocation}
      />,
    );

    // Safe markdown renders valid https link and neutralizes javascript: scheme
    expect(screen.getByRole("link", { name: "safe link" })).toHaveAttribute(
      "href",
      "https://example.com",
    );
    expect(screen.queryByRole("link", { name: "xss" })).not.toBeInTheDocument();
    expect(screen.getByText("print(42)")).toBeInTheDocument();

    // Tool card shows Code Mode badge, expands details, and jumps to file location
    expect(screen.getByText("Code Mode", { selector: ".tool-feature-badge" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /src\/main\.py:10/i }));
    expect(onOpenLocation).toHaveBeenCalledWith("src/main.py", 10);

    await user.click(screen.getByRole("button", { name: /execute_code \[code-mode\]/i }));
    expect(screen.getByText(/Diff: src\/main\.py/i)).toBeInTheDocument();

    // Config selector change triggers onChangeConfig
    await user.selectOptions(screen.getByLabelText("Mode"), "code_mode");
    expect(onChangeConfig).toHaveBeenCalledWith("mode", "code_mode");

    // Approval dialog responds with optionId
    expect(screen.getByRole("dialog", { name: "Tool permission request" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Allow once" }));
    expect(onRespondPermission).toHaveBeenCalledWith(99, "allow_once");

    // Slash command autocomplete inserts /diff and submits on Enter
    const composer = screen.getByLabelText("Agent prompt");
    await user.type(composer, "/di");
    expect(screen.getByRole("listbox", { name: "Slash commands" })).toBeInTheDocument();
    await user.keyboard("{Tab}");
    await waitFor(() => {
      expect(composer).toHaveValue("/diff ");
    });
    await user.type(composer, "{Enter}");
    expect(onSendPrompt).toHaveBeenCalledWith("/diff", [], [], "agent");
  });
});

function renderComposer(overrides: { imageInputSupported?: boolean; timeline?: TimelineEntry[] }) {
  const onSendPrompt = vi.fn();
  render(
    <AgentPanel
      connected
      connectionState="connected"
      sessions={[{ sessionId: "sess_1", cwd: "/tmp/repo", title: "Session 1" }]}
      activeSessionId="sess_1"
      configOptions={[]}
      availableCommands={[]}
      planEntries={[]}
      timeline={overrides.timeline ?? []}
      pendingPermission={null}
      promptRunning={false}
      agentError=""
      imageInputSupported={overrides.imageInputSupported}
      onDismissError={vi.fn()}
      onSelectSession={vi.fn()}
      onNewSession={vi.fn()}
      onChangeConfig={vi.fn()}
      onSendPrompt={onSendPrompt}
      onCancelTurn={vi.fn()}
      onRespondPermission={vi.fn()}
      onOpenLocation={vi.fn()}
    />,
  );
  return { onSendPrompt };
}

function pngFile(name: string): File {
  // 1x1 transparent PNG
  const bytes = Uint8Array.from(
    atob(
      "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=",
    ),
    (c) => c.charCodeAt(0),
  );
  return new File([bytes], name, { type: "image/png" });
}

function clipboardWith(files: File[], text = ""): DataTransfer {
  return {
    items: files.map((file) => ({ kind: "file", type: file.type, getAsFile: () => file })),
    files,
    types: ["Files"],
    getData: (format: string) => (format === "text/plain" ? text : ""),
  } as unknown as DataTransfer;
}

describe("AgentPanel after a turn stopped at a limit", () => {
  it("goes on from where it stopped, without sending the first prompt again", async () => {
    const user = userEvent.setup();
    const { onSendPrompt } = renderComposer({
      timeline: [
        {
          id: "err-1",
          kind: "error",
          prompt: "Fix every test",
          error: {
            code: "budget",
            title: "Stopped at agent-forge's step limit for one run",
            cause: "This is agent-forge's own per-run limit, not your provider account.",
            actions: [
              { id: "continue", label: "Continue with more budget" },
              { id: "retry", label: "Try again" },
            ],
            detail: "Max iterations reached",
          },
        } as TimelineEntry,
      ],
    });
    const card = screen.getByRole("alert", { name: /step limit/ });
    await user.click(within(card).getByRole("button", { name: "Continue with more budget" }));
    expect(onSendPrompt).toHaveBeenCalledTimes(1);
    expect(onSendPrompt.mock.calls[0][0]).toBe(CONTINUE_PROMPT);
  });
});

describe("AgentPanel image attachments", () => {
  it("attaches a pasted image, previews it, and sends it with the prompt", async () => {
    const user = userEvent.setup();
    const { onSendPrompt } = renderComposer({ imageInputSupported: true });
    const composer = screen.getByLabelText("Agent prompt");

    fireEvent.paste(composer, { clipboardData: clipboardWith([pngFile("shot.png")]) });
    const preview = await screen.findByRole("img", { name: "shot.png" });
    expect(preview.getAttribute("src")).toMatch(/^data:image\/png;base64,/);

    // An image alone is enough to enable Send.
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
    await user.type(composer, "What is wrong here?{Enter}");

    expect(onSendPrompt).toHaveBeenCalledTimes(1);
    const [text, images] = onSendPrompt.mock.calls[0];
    expect(text).toBe("What is wrong here?");
    expect(images).toHaveLength(1);
    expect(images[0]).toMatchObject({ name: "shot.png", mimeType: "image/png" });
    expect(images[0].data).toMatch(/^iVBOR/);
    expect(screen.queryByRole("img", { name: "shot.png" })).not.toBeInTheDocument();
  });

  it("adds images from the file picker and removes them", async () => {
    const user = userEvent.setup();
    renderComposer({ imageInputSupported: true });

    await user.upload(screen.getByTestId("agent-image-input"), [pngFile("a.png"), pngFile("b.png")]);
    expect(await screen.findByRole("img", { name: "a.png" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "b.png" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Remove a.png" }));
    expect(screen.queryByRole("img", { name: "a.png" })).not.toBeInTheDocument();
    expect(screen.getByRole("img", { name: "b.png" })).toBeInTheDocument();
  });

  it("rejects files that are not supported images", async () => {
    renderComposer({ imageInputSupported: true });
    const svg = new File(["<svg/>"], "logo.svg", { type: "image/svg+xml" });

    fireEvent.paste(screen.getByLabelText("Agent prompt"), { clipboardData: clipboardWith([svg]) });
    expect(await screen.findByRole("alert")).toHaveTextContent(/not a PNG, JPEG, GIF, or WebP/);
  });

  it("explains when the agent cannot take images and hides the attach button", async () => {
    renderComposer({ imageInputSupported: false });
    expect(screen.queryByRole("button", { name: "Attach image" })).not.toBeInTheDocument();

    fireEvent.paste(screen.getByLabelText("Agent prompt"), {
      clipboardData: clipboardWith([pngFile("shot.png")]),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(/does not accept images/);
  });

  it("shows sent images in the conversation", () => {
    renderComposer({
      timeline: [
        {
          kind: "user",
          id: "u-1",
          text: "Match this mockup",
          images: [{ mimeType: "image/png", data: "iVBORw0KGgo=" }],
        },
      ],
    });
    expect(screen.getByRole("img", { name: "Attached image 1" })).toHaveAttribute(
      "src",
      "data:image/png;base64,iVBORw0KGgo=",
    );
    expect(screen.getByText("Match this mockup")).toBeInTheDocument();
  });
});

describe("AgentPanel side panel", () => {
  it("resizes the side panel from the divider and reports the new width", () => {
    const onSideWidthChange = vi.fn();
    render(
      <AgentPanel
        connected
        connectionState="connected"
        sessions={[]}
        activeSessionId={null}
        configOptions={[]}
        availableCommands={[]}
        planEntries={[]}
        timeline={[]}
        pendingPermission={null}
        promptRunning={false}
        agentError=""
        onDismissError={vi.fn()}
        onSelectSession={vi.fn()}
        onNewSession={vi.fn()}
        onChangeConfig={vi.fn()}
        onSendPrompt={vi.fn()}
        onCancelTurn={vi.fn()}
        onRespondPermission={vi.fn()}
        onOpenLocation={vi.fn()}
        headerMiddle={<span>thread summary</span>}
        sidePanel={<p>one thread</p>}
        sideWidth={40}
        onSideWidthChange={onSideWidthChange}
      />,
    );
    expect(document.querySelector(".agent-panel-header")).toHaveTextContent("thread summary");
    const divider = screen.getByRole("separator", { name: "Resize thread panel" });
    expect(divider).toHaveAttribute("aria-valuenow", "40");
    // Moving the divider left widens the side panel.
    fireEvent.keyDown(divider, { key: "ArrowLeft" });
    expect(onSideWidthChange).toHaveBeenLastCalledWith(42);
    fireEvent.doubleClick(divider);
    expect(onSideWidthChange).toHaveBeenLastCalledWith(50);
  });

  it("keeps the dry run offer when the model has no API key (#711)", async () => {
    const user = userEvent.setup();
    const onDryRun = vi.fn();
    render(
      <AgentPanel
        connected
        connectionState="connected"
        sessions={[{ sessionId: "sess_1", cwd: "/tmp/repo", title: "Session 1" }]}
        activeSessionId="sess_1"
        configOptions={[]}
        availableCommands={[]}
        planEntries={[]}
        timeline={[]}
        pendingPermission={null}
        promptRunning={false}
        agentError=""
        onDismissError={vi.fn()}
        onSelectSession={vi.fn()}
        onNewSession={vi.fn()}
        onChangeConfig={vi.fn()}
        onSendPrompt={vi.fn()}
        onCancelTurn={vi.fn()}
        onRespondPermission={vi.fn()}
        onOpenLocation={vi.fn()}
        missingKey={{ provider: "anthropic", label: "Anthropic", envVar: "ANTHROPIC_API_KEY" }}
        onAddKey={vi.fn()}
        onDryRun={onDryRun}
        modelHealth={{
          status: "error",
          model: "claude-haiku-5-5",
          error: {
            code: "missing_key",
            title: "No API key is set for this provider",
            cause: "Add a key in Studio.",
            actions: [],
            detail: "",
          },
        }}
      />,
    );

    expect(screen.getByText(/Anthropic needs an API key/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try a dry run" }));
    expect(onDryRun).toHaveBeenCalled();
  });
});
