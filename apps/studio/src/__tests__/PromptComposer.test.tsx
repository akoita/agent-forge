import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef, useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { AgentPanel } from "../components/AgentPanel";
import { PromptComposer, type ComposerHandle } from "../components/PromptComposer";
import type { SessionConfigOption } from "../types/acp";
import type { TreeEntry } from "../types/workspace";

const files: TreeEntry[] = [
  { path: "src", name: "src", kind: "directory", size: 0, mtime_ns: 1 },
  { path: "src/main.py", name: "main.py", kind: "file", size: 1, mtime_ns: 1 },
  { path: "src/models/pet.py", name: "pet.py", kind: "file", size: 1, mtime_ns: 1 },
  { path: "README.md", name: "README.md", kind: "file", size: 1, mtime_ns: 1 },
];

const modelOption: SessionConfigOption = {
  id: "model",
  name: "Model",
  type: "select",
  currentValue: "claude-haiku-5-5",
  options: [
    { value: "claude-haiku-5-5", name: "claude-haiku-5-5" },
    { value: "claude-sonnet-5-6", name: "claude-sonnet-5-6" },
  ],
};

interface HarnessProps {
  running?: boolean;
  history?: string[];
  onSend?: (text: string) => void;
  onCancel?: () => void;
  draftStore?: Map<string, string>;
  sessionId?: string;
}

function renderComposer(props: HarnessProps = {}) {
  const onSend = vi.fn(props.onSend);
  const onCancel = vi.fn(props.onCancel);
  const onChangeConfig = vi.fn();
  const view = render(
    <PromptComposer
      sessionId={props.sessionId ?? "s1"}
      enabled
      promptRunning={props.running ?? false}
      availableCommands={[{ name: "diff", description: "Show the diff." }]}
      configOptions={[modelOption]}
      imageInputSupported={false}
      files={files}
      history={props.history ?? []}
      draftStore={props.draftStore}
      onChangeConfig={onChangeConfig}
      onSend={(text) => onSend(text)}
      onCancel={onCancel}
    />,
  );
  return { ...view, onSend, onCancel, onChangeConfig, box: screen.getByLabelText("Agent prompt") };
}

describe("PromptComposer", () => {
  it("sends on Enter, keeps Shift+Enter as a new line, and clears the box", async () => {
    const user = userEvent.setup();
    const { box, onSend } = renderComposer();
    await user.type(box, "first line{Shift>}{Enter}{/Shift}second{Enter}");
    expect(onSend).toHaveBeenCalledWith("first line\nsecond");
    expect(box).toHaveValue("");
  });

  it("completes @ file mentions with a fuzzy picker", async () => {
    const user = userEvent.setup();
    const { box, onSend } = renderComposer();
    await user.type(box, "Fix @pet");
    const menu = screen.getByRole("listbox", { name: "Workspace files" });
    expect(menu).toHaveTextContent("src/models/pet.py");
    expect(menu).not.toHaveTextContent("README.md");
    await user.keyboard("{Enter}");
    expect(box).toHaveValue("Fix @src/models/pet.py ");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    await user.type(box, "please{Enter}");
    expect(onSend).toHaveBeenCalledWith("Fix @src/models/pet.py please");
  });

  it("attaches folders, symbols and live context as chips", async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    const loadSymbols = vi.fn();
    render(
      <PromptComposer
        sessionId="s1"
        enabled
        promptRunning={false}
        availableCommands={[]}
        configOptions={[]}
        imageInputSupported={false}
        files={files}
        mentions={{
          context: () => [
            { kind: "terminal", label: "Terminal output", text: "$ pytest\n1 failed" },
            {
              kind: "selection",
              label: "Selection, src/main.py line 3",
              path: "src/main.py",
              line: 3,
              endLine: 3,
              text: "x = 1",
            },
          ],
          symbols: [
            {
              name: "adopt",
              kind: "method",
              path: "src/models/pet.py",
              line: 7,
              parent: "Pet",
              signature: "def adopt(self)",
            },
          ],
          loadSymbols,
        }}
        history={[]}
        onChangeConfig={vi.fn()}
        onSend={onSend}
        onCancel={vi.fn()}
      />,
    );
    const box = screen.getByLabelText("Agent prompt");
    await user.type(box, "Why @");
    const menu = screen.getByRole("listbox", { name: "Context to attach" });
    // With nothing typed, live context comes first.
    expect(menu.querySelectorAll("[role=option]")[0]).toHaveTextContent("Terminal output");
    expect(loadSymbols).toHaveBeenCalled();
    await user.keyboard("{Enter}");
    expect(box).toHaveValue("Why ");

    await user.type(box, "does @adopt");
    expect(screen.getByRole("listbox", { name: "Context to attach" })).toHaveTextContent("Pet.adopt");
    await user.keyboard("{Enter}");
    await user.type(box, "fail in @src");
    await user.keyboard("{Enter}");

    const chips = screen.getByRole("list", { name: "Attached context" });
    expect(chips).toHaveTextContent("Terminal output");
    expect(chips).toHaveTextContent("Pet.adopt");
    expect(chips).toHaveTextContent("src/");
    await user.click(screen.getByRole("button", { name: "Remove Terminal output" }));
    expect(chips).not.toHaveTextContent("Terminal output");

    await user.type(box, "?{Enter}");
    expect(onSend).toHaveBeenCalledWith(
      "Why does @Pet.adopt fail in @src/ ?",
      [],
      [
        { kind: "symbol", label: "Pet.adopt", path: "src/models/pet.py", line: 7, detail: "def adopt(self)" },
        { kind: "folder", label: "src/", path: "src" },
      ],
      "agent",
    );
    expect(screen.queryByRole("list", { name: "Attached context" })).not.toBeInTheDocument();
  });

  it("walks back through earlier prompts with the arrow keys", async () => {
    const user = userEvent.setup();
    const { box } = renderComposer({ history: ["run the tests", "start the server"] });
    await user.type(box, "draft");
    await user.clear(box);
    await user.keyboard("{ArrowUp}");
    expect(box).toHaveValue("start the server");
    await user.keyboard("{ArrowUp}");
    expect(box).toHaveValue("run the tests");
    await user.keyboard("{ArrowDown}{ArrowDown}");
    expect(box).toHaveValue("");
  });

  it("queues follow-ups while the agent works and sends them when it finishes", async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    function Harness() {
      const [running, setRunning] = useState(true);
      return (
        <>
          <button type="button" onClick={() => setRunning(false)}>
            finish
          </button>
          <PromptComposer
            sessionId="s1"
            enabled
            promptRunning={running}
            availableCommands={[]}
            configOptions={[]}
            imageInputSupported={false}
            files={[]}
            history={[]}
            onChangeConfig={() => {}}
            onSend={(text) => {
              onSend(text);
              setRunning(true);
            }}
            onCancel={() => {}}
          />
        </>
      );
    }
    render(<Harness />);
    const box = screen.getByLabelText("Agent prompt");
    await user.type(box, "also add a test{Enter}");
    await user.type(box, "then update the docs{Enter}");
    expect(onSend).not.toHaveBeenCalled();
    const queue = screen.getByRole("list", { name: "Queued messages" });
    expect(queue).toHaveTextContent("Nextalso add a test");
    expect(queue).toHaveTextContent("Queuedthen update the docs");
    expect(screen.getByRole("button", { name: "Queue" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "finish" }));
    expect(onSend).toHaveBeenCalledTimes(1);
    expect(onSend).toHaveBeenCalledWith("also add a test");
    expect(queue).not.toHaveTextContent("also add a test");

    // Edit pulls a queued message back into the box.
    await user.click(screen.getByRole("button", { name: "Edit" }));
    expect(box).toHaveValue("then update the docs");
    expect(screen.queryByRole("list", { name: "Queued messages" })).not.toBeInTheDocument();
  });

  it("stops a running turn with Esc", async () => {
    const user = userEvent.setup();
    const { box, onCancel } = renderComposer({ running: true });
    box.focus();
    await user.keyboard("{Escape}");
    expect(onCancel).toHaveBeenCalled();
  });

  it("keeps a separate draft for each conversation", async () => {
    const user = userEvent.setup();
    const draftStore = new Map<string, string>();
    const props = {
      enabled: true,
      promptRunning: false,
      availableCommands: [],
      configOptions: [],
      imageInputSupported: false,
      files: [],
      history: [],
      draftStore,
      onChangeConfig: () => {},
      onSend: () => {},
      onCancel: () => {},
    };
    const view = render(<PromptComposer sessionId="a" {...props} />);
    await user.type(screen.getByLabelText("Agent prompt"), "half-written idea");
    view.rerender(<PromptComposer sessionId="b" {...props} />);
    expect(screen.getByLabelText("Agent prompt")).toHaveValue("");
    view.rerender(<PromptComposer sessionId="a" {...props} />);
    expect(screen.getByLabelText("Agent prompt")).toHaveValue("half-written idea");
    view.unmount();
    render(<PromptComposer sessionId="a" {...props} />);
    expect(screen.getByLabelText("Agent prompt")).toHaveValue("half-written idea");
  });

  it("puts the model picker next to the box and lets the panel seed a prompt", async () => {
    const user = userEvent.setup();
    const ref = createRef<ComposerHandle>();
    const onChangeConfig = vi.fn();
    render(
      <PromptComposer
        ref={ref}
        sessionId="s1"
        enabled
        promptRunning={false}
        availableCommands={[]}
        configOptions={[modelOption]}
        imageInputSupported={false}
        files={[]}
        history={[]}
        onChangeConfig={onChangeConfig}
        onSend={() => {}}
        onCancel={() => {}}
      />,
    );
    await user.click(screen.getByRole("button", { name: /^Model:/ }));
    await user.click(screen.getByRole("option", { name: /claude-sonnet-5-6/ }));
    expect(onChangeConfig).toHaveBeenCalledWith("model", "claude-sonnet-5-6");
    act(() => ref.current?.setDraft("Run the tests"));
    expect(screen.getByLabelText("Agent prompt")).toHaveValue("Run the tests");
    expect(screen.getByLabelText("Agent prompt")).toHaveFocus();
  });
});

describe("PromptComposer settings chips", () => {
  it("names the full model in a tooltip and says what the extra settings are", async () => {
    const user = userEvent.setup();
    const select = (id: string, name: string, value: string): SessionConfigOption => ({
      id,
      name,
      type: "select",
      currentValue: value,
      options: [{ value, name: value }],
    });
    render(
      <PromptComposer
        sessionId="s1"
        enabled
        promptRunning={false}
        availableCommands={[]}
        configOptions={[
          {
            ...modelOption,
            options: [
              {
                value: "claude-haiku-5-5",
                name: "claude-haiku-5-5 · anthropic",
                description: "Active session model",
              },
            ],
          },
          select("mode", "Mode", "code"),
          select("provider", "Provider", "anthropic"),
          select("approval_mode", "Approvals", "prompt"),
          select("network", "Network", "off"),
        ]}
        imageInputSupported={false}
        files={[]}
        history={[]}
        onChangeConfig={() => {}}
        onSend={() => {}}
        onCancel={() => {}}
      />,
    );
    expect(screen.getByRole("button", { name: /^Model:/ })).toHaveAttribute(
      "title",
      "Model: claude-haiku-5-5 · anthropic (Active session model)",
    );
    const more = screen.getByRole("button", { name: "1 more" });
    expect(more).toHaveAttribute("title", "Show more settings: Network");
    await user.click(more);
    expect(screen.getByLabelText("Network")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Fewer" })).toBeInTheDocument();
    // The model chip names and switches the provider, so no Provider chip (#562).
    expect(screen.queryByLabelText("Provider")).not.toBeInTheDocument();
  });

  it("names settings whose value does not read on its own, and drops covered ones", () => {
    const select = (id: string, name: string, value: string): SessionConfigOption => ({
      id,
      name,
      type: "select",
      currentValue: value,
      options: [{ value, name: value }],
    });
    render(
      <PromptComposer
        sessionId="s1"
        enabled
        promptRunning={false}
        availableCommands={[]}
        configOptions={[
          modelOption,
          select("effort", "Effort", "default"),
          select("mode", "Mode", "code"),
          select("execution_mode", "Execution", "tool_calling"),
        ]}
        imageInputSupported={false}
        files={[]}
        history={[]}
        onChangeConfig={() => {}}
        onSend={() => {}}
        onCancel={() => {}}
      />,
    );
    const effort = screen.getByLabelText("Effort").closest("label");
    expect(effort).toHaveClass("composer-chip-named");
    expect(effort).toHaveTextContent(/^Effort/);
    expect(screen.getByRole("button", { name: /^Model:/ })).not.toHaveClass("composer-chip-named");
    // Mode offers Code Mode, so the Execution chip would only repeat it.
    expect(screen.queryByLabelText("Execution")).not.toBeInTheDocument();
  });
});

describe("AgentPanel starter prompts", () => {
  it("fills the box from a starter card in an empty conversation", async () => {
    const user = userEvent.setup();
    render(
      <AgentPanel
        connected
        connectionState="connected"
        sessions={[]}
        activeSessionId="s1"
        configOptions={[]}
        availableCommands={[]}
        planEntries={[]}
        timeline={[]}
        pendingPermission={null}
        promptRunning={false}
        agentError=""
        onDismissError={() => {}}
        onSelectSession={() => {}}
        onNewSession={() => {}}
        onChangeConfig={() => {}}
        onSendPrompt={() => {}}
        onCancelTurn={() => {}}
        onRespondPermission={() => {}}
        onOpenLocation={() => {}}
      />,
    );
    await user.click(screen.getByRole("button", { name: /Run the tests/ }));
    expect(screen.getByLabelText("Agent prompt")).toHaveValue(
      "Run the test suite and summarize any failures with their likely cause.",
    );
  });
});

describe("PromptComposer skills", () => {
  it("offers a skill in the / menu, marked as a skill, and inserts its name", async () => {
    const user = userEvent.setup();
    render(
      <PromptComposer
        sessionId="s1"
        enabled
        promptRunning={false}
        availableCommands={[
          { name: "diff", description: "Show the diff." },
          {
            name: "release-notes",
            description: "Write release notes.",
            input: { hint: "what to do with this skill" },
            _meta: { agentForge: { kind: "skill", scope: "project" } },
          },
        ]}
        configOptions={[modelOption]}
        imageInputSupported={false}
        files={[]}
        history={[]}
        onChangeConfig={() => {}}
        onSend={() => {}}
        onCancel={() => {}}
      />,
    );
    const box = screen.getByLabelText("Agent prompt");
    await user.type(box, "/rel");
    const option = screen.getByRole("option", { name: /\/release-notes/ });
    expect(option).toHaveTextContent("Skill · Write release notes.");
    expect(option).not.toHaveTextContent("what to do with this skill");
    await user.click(option);
    expect(box).toHaveValue("/release-notes ");
  });
});
