import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { StudioApp } from "../App";
import type { EditorRendererProps } from "../components/CodeEditorPane";
import type { DiffRendererProps } from "../components/DiffReviewPane";
import type { WebSocketLike } from "../services/acpClient";
import type {
  ACPConnectionListener,
  ACPPermissionListener,
  ACPTransport,
  ACPUpdateListener,
} from "../types/acp";
import type { MemoryEntry, PreviewPort, TreeEntry, WorkspaceTransport } from "../types/workspace";

function TestEditorWidget({ path: filePath, value, diagnostics, onChange, onSave }: EditorRendererProps) {
  return (
    <div data-testid="mock-monaco">
      <div data-testid="editor-meta">
        {filePath} (markers: {diagnostics.length})
      </div>
      <textarea
        aria-label="Code Editor"
        value={value}
        onChange={(ev) => onChange(ev.target.value)}
        onKeyDown={(ev) => {
          if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
            ev.preventDefault();
            onSave();
          }
        }}
      />
    </div>
  );
}

function TestDiffWidget({ diff }: DiffRendererProps) {
  return (
    <div data-testid="mock-monaco-diff">
      {diff.oldText} -&gt; {diff.newText}
    </div>
  );
}

class FakeTerminalSocket implements WebSocketLike {
  readyState = 1;
  sent: string[] = [];
  addEventListener(type: "open" | "message" | "close" | "error", cb: (...args: never[]) => void): void {
    if (type === "open") {
      setTimeout(() => (cb as () => void)(), 0);
    }
  }
  send(data: string): void {
    this.sent.push(data);
  }
  close(): void {}
}

function createFakeAcpTransport(): ACPTransport {
  const updateListeners = new Set<ACPUpdateListener>();
  const permListeners = new Set<ACPPermissionListener>();
  const connListeners = new Set<ACPConnectionListener>();
  return {
    connect: vi.fn(async () => {
      for (const cb of connListeners) cb("connected");
    }),
    disconnect: vi.fn(() => {
      for (const cb of connListeners) cb("disconnected");
    }),
    getConnectionState: () => "disconnected",
    initialize: vi.fn(async () => ({
      protocolVersion: 1,
      agentCapabilities: { loadSession: true },
    })),
    listSessions: vi.fn(async () => ({ sessions: [] })),
    newSession: vi.fn(async () => ({ sessionId: "sess_test", configOptions: [] })),
    loadSession: vi.fn(async () => ({ configOptions: [] })),
    sendPrompt: vi.fn(async (sessionId: string, text: string) => {
      for (const cb of updateListeners) {
        cb(sessionId, {
          sessionUpdate: "tool_call",
          toolCallId: "call-edit-1",
          title: "edit_file",
          kind: "edit",
          status: "completed",
        });
        cb(sessionId, {
          sessionUpdate: "tool_call_update",
          toolCallId: "call-edit-1",
          status: "completed",
          content: [
            {
              type: "diff",
              path: "/workspace/src/main.py",
              oldText: "print('hello')\n",
              newText: "print('from diff')\n",
            },
          ],
        });
        cb(sessionId, {
          sessionUpdate: "agent_message_chunk",
          content: { type: "text", text: `Reply to: ${text}` },
        });
      }
      return {
        stopReason: "end_turn" as const,
        _meta: { agentForge: { receipt: { files: [{ path: "src/main.py", added: 1, removed: 1, edits: 1 }] } } },
      };
    }),
    cancelSession: vi.fn(),
    setConfigOption: vi.fn(async () => ({ configOptions: [] })),
    setMode: vi.fn(async () => {}),
    respondToPermission: vi.fn(),
    onSessionUpdate: (cb) => {
      updateListeners.add(cb);
      return () => updateListeners.delete(cb);
    },
    onPermissionRequest: (cb) => {
      permListeners.add(cb);
      return () => permListeners.delete(cb);
    },
    onConnectionChange: (cb) => {
      connListeners.add(cb);
      return () => connListeners.delete(cb);
    },
    setReadFileHandler: vi.fn(),
  };
}

function createFakeTransport(): WorkspaceTransport & { files: Map<string, string> } {
  const files = new Map<string, string>([
    ["src/main.py", "print('hello')\n"],
    ["src/helper.py", "VALUE = 1\n"],
  ]);
  const memory: MemoryEntry[] = [];
  const tree: TreeEntry[] = [
    { path: "src", name: "src", kind: "directory", size: 0, mtime_ns: 1 },
    { path: "src/main.py", name: "main.py", kind: "file", size: 15, mtime_ns: 1 },
    { path: "src/helper.py", name: "helper.py", kind: "file", size: 10, mtime_ns: 1 },
  ];

  return {
    files,
    connectWithToken: vi.fn(async () => {}),
    logout: vi.fn(async () => {}),
    getWorkspaceRoot: () => "/tmp/repo",
    listTree: vi.fn(async () => tree),
    readFile: vi.fn(async (targetPath: string) => ({
      path: targetPath,
      content: files.get(targetPath) ?? "",
      size: (files.get(targetPath) ?? "").length,
      mtime_ns: 1,
      encoding: "utf-8",
    })),
    writeFile: vi.fn(async (targetPath: string, content: string) => {
      files.set(targetPath, content);
      return { path: targetPath, size: content.length, mtime_ns: 2 };
    }),
    getGitStatus: vi.fn(async () => ({
      branch: "feat/237-studio-web-shell",
      entries: [
        { index: " ", worktree: "M", path: "src/main.py" },
        { index: "?", worktree: "?", path: "src/helper.py" },
      ],
    })),
    getGitDiff: vi.fn(async () => ({ diff: "", truncated: false })),
    listMemory: vi.fn(async () => ({ path: ".agent-forge/memory.md", entries: [...memory], raw: "" })),
    addMemory: vi.fn(async (text: string, category = "general") => {
      const item: MemoryEntry = {
        id: `mem-0000000${memory.length + 1}`,
        category,
        text,
        created_at: "2026-11-27",
      };
      memory.push(item);
      return { path: ".agent-forge/memory.md", entries: [...memory], raw: "", added: true };
    }),
    removeMemory: vi.fn(async (entryId: string) => {
      const idx = memory.findIndex((m) => m.id === entryId);
      if (idx >= 0) memory.splice(idx, 1);
      return { path: ".agent-forge/memory.md", entries: [...memory], raw: "" };
    }),
    clearMemory: vi.fn(async () => {
      const count = memory.length;
      memory.length = 0;
      return { path: ".agent-forge/memory.md", entries: [], raw: "", cleared: count };
    }),
    listThreads: vi.fn(async () => ({
      threads: [{
      id: "tkt-ready-1",
      title: "Ready Super Diff",
      status: "ready" as const,
      state: "ready_for_review",
      kind: "implement",
      checked: true,
      unchecked: false,
      detail: "verified",
      current_step: "",
      steps: 3,
      attempts: 1,
      branch: "agent-forge/super/tkt-ready-1",
      chat_id: "sess_test",
      created_at: "2026-11-27T00:00:00Z",
      updated_at: "2026-11-27T00:00:00Z",
      started_at: 1_700_000_000,
      finished_at: 1_700_000_090,
      queued_notes: 0,
      live: false,
    }],
      counts: { ready: 1 },
      settings: {
        verify_command: null,
        configured_verify_command: "",
        effective_verify_command: "",
        provider: "",
        model: "",
        on_ready: "ask" as const,
        configured_on_ready: "ask" as const,
      },
    })),
    getThread: vi.fn(async () => ({
      ...{
      id: "tkt-ready-1",
      title: "Ready Super Diff",
      status: "ready" as const,
      state: "ready_for_review",
      kind: "implement",
      checked: true,
      unchecked: false,
      detail: "verified",
      current_step: "",
      steps: 3,
      attempts: 1,
      branch: "agent-forge/super/tkt-ready-1",
      chat_id: "sess_test",
      created_at: "2026-11-27T00:00:00Z",
      updated_at: "2026-11-27T00:00:00Z",
      started_at: 1_700_000_000,
      finished_at: 1_700_000_090,
      queued_notes: 0,
      live: false,
    },
      goal: "Update src/main.py",
      follow_ups: [],
      pending_notes: [],
      verification_summary: "verified",
      blocked_reason: "",
      activity: [{ at: 1_700_000_001, kind: "step" as const, text: "write_file src/main.py" }],
      conversation: [{ role: "assistant" as const, text: "Changed the greeting." }],
    })),
    getSuperTicketDiff: vi.fn(async (ticketId: string) => ({
      ticket_id: ticketId,
      branch: "agent-forge/super/tkt-ready-1",
      verification_summary: "verified",
      files: [
        {
          path: "src/main.py",
          oldText: "print('hello')\n",
          newText: "print('super diff')\n",
        },
      ],
      patch: "",
    })),
  };
}


/**
 * Switches back to real timers after running the fake ones still pending.
 *
 * jsdom 31.3 schedules animation frames with the global `setTimeout`. A frame
 * timer left pending in fake time never fires once real timers return, and
 * every later `requestAnimationFrame` in the file then waits forever.
 */
function useRealTimersAfterPendingFrames(): void {
  vi.runOnlyPendingTimers();
  vi.useRealTimers();
}

describe("StudioApp web code editor shell", () => {
  it("connects, edits files, reviews/applies/undoes diffs, opens terminal and memory, and tracks verification", async () => {
    const user = userEvent.setup();
    const transport = createFakeTransport();
    const acpTransport = createFakeAcpTransport();

    render(
      <StudioApp
        transport={transport}
        acpTransport={acpTransport}
        initialDiagnostics={[
          {
            path: "src/helper.py",
            line: 1,
            severity: "error",
            message: "Expected two blank lines",
          },
        ]}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );

    const tokenBox = screen.getByLabelText("ACP Bridge Token");
    await user.type(tokenBox, "fixture-secret");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    await waitFor(() => {
      expect(screen.getByText("feat/237-studio-web-shell")).toBeInTheDocument();
    });
    await user.click(screen.getByRole("button", { name: "src" }));
    expect(screen.getByRole("button", { name: /main\.py/i })).toHaveTextContent("M");
    expect(screen.getByRole("button", { name: /helper\.py/i })).toHaveTextContent("U");

    // Agent Panel connected and responds to a prompt with a diff; no check ran, so it is unchecked (#453)
    const composer = await screen.findByLabelText("Agent prompt");
    await waitFor(() => expect(composer).toBeEnabled());
    await user.type(composer, "Explain main.py{Enter}");
    expect(await screen.findByText("Reply to: Explain main.py")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Verify: unchecked" })).toHaveTextContent("unchecked");
    // The pill opens the verification panel; Escape closes it.
    await user.click(screen.getByRole("button", { name: "Verify: unchecked" }));
    expect(screen.getByRole("region", { name: "Verification" })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("region", { name: "Verification" })).not.toBeInTheDocument();

    // Open inline Diff Review, apply diff, undo diff, then close diff
    await user.click(screen.getByRole("button", { name: "Review Diff" }));
    expect(await screen.findByTestId("mock-monaco-diff")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Apply Diff" }));
    await waitFor(() => {
      expect(transport.writeFile).toHaveBeenCalledWith("src/main.py", "print('from diff')\n");
    });
    await user.click(screen.getByRole("button", { name: "Undo Diff" }));
    await waitFor(() => {
      expect(transport.writeFile).toHaveBeenCalledWith("src/main.py", "print('hello')\n");
    });
    await user.click(screen.getByRole("button", { name: "Close Diff" }));

    // Open Memory Panel and add a note
    await user.click(screen.getByRole("button", { name: "Memory" }));
    await user.type(screen.getByLabelText("Memory learning note"), "Always review diffs");
    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText("Always review diffs")).toBeInTheDocument();

    // Open Terminal Drawer
    await user.click(screen.getAllByRole("button", { name: "Terminal" })[0]);
    expect(await screen.findByRole("region", { name: "Integrated Terminal" })).toBeInTheDocument();

    // Memory holds the side-panel slot; Files takes it back
    expect(screen.queryByRole("complementary", { name: "Workspace Explorer" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Files" }));
    expect(screen.queryByRole("complementary", { name: "Repository Memory Panel" })).not.toBeInTheDocument();

    // Open src/main.py and edit
    const explorer = screen.getByRole("complementary", { name: "Workspace Explorer" });
    await user.click(within(explorer).getByRole("button", { name: /main\.py/i }));
    const editor = await screen.findByLabelText("Code Editor");
    expect(editor).toHaveValue("print('hello')\n");

    await user.clear(editor);
    await user.type(editor, "print('updated')");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();

    // Revert restores saved content
    await user.click(screen.getByRole("button", { name: "Revert" }));
    expect(editor).toHaveValue("print('hello')\n");
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();

    // Edit again and Save via button
    await user.type(editor, "# comment");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(transport.writeFile).toHaveBeenCalledWith("src/main.py", "print('hello')\n# comment");
    });

    // Ctrl+P Quick Open opens src/helper.py
    await user.keyboard("{Control>}p{/Control}");
    const searchInput = await screen.findByLabelText("Search files");
    await user.type(searchInput, "help{Enter}");

    await waitFor(() => {
      expect(screen.getByTestId("editor-meta")).toHaveTextContent("src/helper.py (markers: 1)");
    });

    // Diagnostics bar shows error count and expands drawer
    const diagBtn = screen.getByRole("button", { name: /Errors: 1/i });
    await user.click(diagBtn);
    expect(screen.getByText("Expected two blank lines")).toBeInTheDocument();

    // Hand the chat to the Super-Agent, open its thread, and review the thread's diff
    const sessionsBefore = vi.mocked(acpTransport.newSession).mock.calls.length;
    await user.click(screen.getByRole("button", { name: "Super-Agent" }));
    expect(acpTransport.newSession).toHaveBeenCalledTimes(sessionsBefore);
    // The Super-Agent reports the finished thread on its own, as a card with Open.
    const update = await screen.findByLabelText("Thread update");
    await user.click(within(update).getByRole("button", { name: /Open/ }));
    expect((await screen.findAllByText("Changed the greeting.")).length).toBeGreaterThan(0);
    // The thread opens beside the chat; review the diff from the thread itself.
    const opened = await waitFor(() => {
      const el = document.querySelector<HTMLElement>(".thread-view");
      expect(el).not.toBeNull();
      return el as HTMLElement;
    });
    expect(within(opened).getByText("write_file src/main.py")).toBeInTheDocument();
    await user.click(within(opened).getByRole("button", { name: /Review diff/ }));
    expect(await screen.findByText("print('hello') -> print('super diff')")).toBeInTheDocument();
  });

  it("reloads clean tabs after an agent turn and only hands dirty buffers to the agent", async () => {
    const user = userEvent.setup();
    const transport = createFakeTransport();
    const acpTransport = createFakeAcpTransport();
    const defaultPrompt = acpTransport.sendPrompt;
    acpTransport.sendPrompt = vi.fn(async (sessionId: string, text: string) => {
      // The agent rewrites the file on disk during its turn.
      transport.files.set("src/main.py", "print('rewritten by agent')\n");
      return defaultPrompt(sessionId, text);
    });

    render(
      <StudioApp
        transport={transport}
        acpTransport={acpTransport}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );

    await user.type(screen.getByLabelText("ACP Bridge Token"), "fixture-secret");
    await user.click(screen.getByRole("button", { name: "Connect" }));
    await user.click(await screen.findByRole("button", { name: "src" }));
    await user.click(await screen.findByRole("button", { name: /main\.py/i }));
    const editor = await screen.findByLabelText("Code Editor");
    expect(editor).toHaveValue("print('hello')\n");

    // A clean tab never overrides the file on disk for the agent.
    const handlerCalls = vi.mocked(acpTransport.setReadFileHandler).mock.calls;
    const readBuffer = handlerCalls.at(-1)?.[0];
    expect(readBuffer).toBeTruthy();
    expect(readBuffer?.("/tmp/repo/src/main.py")).toBeNull();

    const composer = await screen.findByLabelText("Agent prompt");
    await waitFor(() => expect(composer).toBeEnabled());
    await user.type(composer, "Rewrite main.py{Enter}");

    await waitFor(() => expect(editor).toHaveValue("print('rewritten by agent')\n"));
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();

    // Unsaved edits are kept and are what the agent reads.
    await user.type(editor, "# mine");
    const latestReadBuffer = vi.mocked(acpTransport.setReadFileHandler).mock.calls.at(-1)?.[0];
    expect(latestReadBuffer?.("/tmp/repo/src/main.py")).toBe(
      "print('rewritten by agent')\n# mine",
    );
  });

  it("starts without a folder, lets the user create one, then starts the agent there", async () => {
    const user = userEvent.setup();
    let root = "";
    const transport = createFakeTransport();
    transport.getWorkspaceRoot = () => root;
    transport.getSuggestedWorkspace = () => root || "/home/dev";
    transport.browseFolders = vi.fn(async (path?: string) => ({
      path: path || "/home/dev",
      parent: "/home",
      entries: [{ name: "projects", path: "/home/dev/projects" }],
      truncated: false,
    }));
    transport.openWorkspace = vi.fn(async (path: string) => {
      root = path;
      return path;
    });
    const acpTransport = createFakeAcpTransport();

    render(
      <StudioApp
        transport={transport}
        acpTransport={acpTransport}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );

    await user.type(screen.getByLabelText("ACP Bridge Token"), "fixture-secret");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    // Studio suggests a folder on the welcome screen but does not block the UI with a dialog.
    expect(await screen.findByText("Connected. Open a folder to start.")).toBeInTheDocument();
    expect(screen.queryByRole("dialog", { name: "Open a folder" })).not.toBeInTheDocument();
    expect(transport.listTree).not.toHaveBeenCalled();
    expect(acpTransport.newSession).not.toHaveBeenCalled();

    // Nothing talks about a folder before there is one.
    for (const name of ["Chat", "Sessions", "Files", "Memory", "Extensions"]) {
      expect(screen.getByRole("button", { name })).toBeDisabled();
    }
    expect(screen.queryByRole("complementary", { name: "Workspace Explorer" })).not.toBeInTheDocument();

    // The picker can be dismissed even while no folder is open.
    await user.click(screen.getByRole("button", { name: "Open folder" }));
    expect(await screen.findByRole("dialog", { name: "Open a folder" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog", { name: "Open a folder" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Open folder" }));
    expect(await screen.findByRole("button", { name: "projects/" })).toBeInTheDocument();

    await user.type(screen.getByLabelText("New folder name"), "scratch-app");
    await user.click(screen.getByRole("button", { name: "Create and open" }));

    await waitFor(() =>
      expect(transport.openWorkspace).toHaveBeenCalledWith("/home/dev/scratch-app", true),
    );
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Open a folder" })).not.toBeInTheDocument(),
    );
    await waitFor(() => expect(transport.listTree).toHaveBeenCalled());
    await waitFor(() =>
      expect(acpTransport.newSession).toHaveBeenCalledWith("/home/dev/scratch-app"),
    );
    expect(screen.getByText("scratch-app")).toBeInTheDocument();

    // Switching folders later offers Cancel and opens the typed path.
    await user.click(screen.getByRole("button", { name: "Open Folder" }));
    const pathBox = await screen.findByLabelText("Folder path");
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    await user.clear(pathBox);
    await user.type(pathBox, "/home/dev/projects");
    await user.click(screen.getByRole("button", { name: "Open" }));
    await waitFor(() =>
      expect(transport.openWorkspace).toHaveBeenLastCalledWith("/home/dev/projects", false),
    );
    await waitFor(() =>
      expect(acpTransport.newSession).toHaveBeenLastCalledWith("/home/dev/projects"),
    );
  });

  it("connects from a #token link and removes the token from the address bar", async () => {
    window.history.replaceState(null, "", "/#token=fragment-secret");
    const transport = createFakeTransport();
    const acpTransport = createFakeAcpTransport();

    render(
      <StudioApp
        transport={transport}
        acpTransport={acpTransport}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );

    await waitFor(() =>
      expect(transport.connectWithToken).toHaveBeenCalledWith("fragment-secret"),
    );
    expect(window.location.hash).toBe("");
    expect(window.location.href).not.toContain("fragment-secret");
    await waitFor(() => expect(acpTransport.newSession).toHaveBeenCalled());
  });

  it("reconnects on reload with the session cookie and falls back to the token form", async () => {
    window.history.replaceState(null, "", "/");
    const transport = createFakeTransport();
    transport.resumeSession = vi.fn(async () => true);
    const acpTransport = createFakeAcpTransport();

    const view = render(
      <StudioApp
        transport={transport}
        acpTransport={acpTransport}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );
    await waitFor(() => expect(acpTransport.newSession).toHaveBeenCalled());
    expect(transport.connectWithToken).not.toHaveBeenCalled();
    view.unmount();

    const expired = createFakeTransport();
    expired.resumeSession = vi.fn(async () => false);
    render(
      <StudioApp
        transport={expired}
        acpTransport={createFakeAcpTransport()}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );
    await waitFor(() => expect(expired.resumeSession).toHaveBeenCalled());
    expect(await screen.findByLabelText("ACP Bridge Token")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Connect" })).toBeEnabled();
  });

  it("says so when the bridge signs the tab out, and comes back after a sign-in elsewhere", async () => {
    window.history.replaceState(null, "", "/");
    const transport = createFakeTransport();
    transport.resumeSession = vi.fn(async () => true);
    let notify: (signedIn: boolean) => void = () => {};
    transport.onSignInChange = (listener) => {
      notify = listener;
      return () => {};
    };
    transport.reauthenticate = vi.fn(async () => {
      notify(true);
      return "ok" as const;
    });
    render(
      <StudioApp
        transport={transport}
        acpTransport={createFakeAcpTransport()}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );
    await screen.findByRole("button", { name: "Terminal" });

    act(() => notify(false));
    expect(await screen.findByLabelText("ACP Bridge Token")).toBeInTheDocument();
    expect(screen.getByText(/no longer signed in to Agent Forge Studio/)).toBeInTheDocument();

    act(() => void window.dispatchEvent(new Event("focus")));
    expect(await screen.findByRole("button", { name: "Terminal" })).toBeInTheDocument();
    expect(screen.queryByText(/no longer signed in/)).not.toBeInTheDocument();
  });

  it("follows disk changes live and offers to resolve conflicts with unsaved edits", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const transport = createFakeTransport();
    let emit: ((change: { added: string[]; modified: string[]; deleted: string[] }) => void) | null =
      null;
    const stop = vi.fn();
    transport.watchWorkspace = vi.fn((onChange) => {
      emit = onChange;
      return stop;
    });

    const view = render(
      <StudioApp
        transport={transport}
        acpTransport={createFakeAcpTransport()}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );
    await user.type(screen.getByLabelText("ACP Bridge Token"), "fixture-secret");
    await user.click(screen.getByRole("button", { name: "Connect" }));
    await user.click(await screen.findByRole("button", { name: "src" }));
    await user.click(await screen.findByRole("button", { name: /main\.py/i }));
    const editor = await screen.findByLabelText("Code Editor");
    await waitFor(() => expect(emit).not.toBeNull());

    // A clean tab follows the disk without any agent turn.
    transport.files.set("src/main.py", "print('changed in terminal')\n");
    act(() => emit?.({ added: [], modified: ["src/main.py"], deleted: [] }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200);
    });
    await waitFor(() => expect(editor).toHaveValue("print('changed in terminal')\n"));

    // Unsaved edits are kept and a conflict bar offers both versions.
    await user.type(editor, "# mine");
    transport.files.set("src/main.py", "print('agent again')\n");
    act(() => emit?.({ added: [], modified: ["src/main.py"], deleted: [] }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200);
    });
    expect(await screen.findByText(/changed on disk while you have unsaved edits/)).toBeInTheDocument();
    expect(editor).toHaveValue("print('changed in terminal')\n# mine");

    await user.click(screen.getByRole("button", { name: "Load disk version" }));
    expect(editor).toHaveValue("print('agent again')\n");
    expect(screen.queryByText(/changed on disk/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();

    view.unmount();
    expect(stop).toHaveBeenCalled();
    useRealTimersAfterPendingFrames();
  });

  it("previews a server the agent started inside Studio", async () => {
    const user = userEvent.setup();
    const transport = createFakeTransport();
    const ports: PreviewPort[] = [{ sessionId: "sess-1", port: 5173, url: null }];
    transport.listPreviewPorts = vi.fn(async () => ports);
    transport.forwardPreviewPort = vi.fn(async () => "http://127.0.0.1:41234/");

    render(
      <StudioApp
        transport={transport}
        acpTransport={createFakeAcpTransport()}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );
    await user.type(screen.getByLabelText("ACP Bridge Token"), "fixture-secret");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    // A server already running at connect time gets a chip but does not take over the editor.
    const chip = await screen.findByRole("button", { name: /5173/ });
    expect(screen.queryByTitle("Preview of port 5173")).not.toBeInTheDocument();
    await user.click(chip);

    const frame = await screen.findByTitle("Preview of port 5173");
    expect(frame).toHaveAttribute("src", "http://127.0.0.1:41234/");
    expect(transport.forwardPreviewPort).toHaveBeenCalledWith(5173, "sess-1");
    expect(screen.getByText("Previewing port 5173")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Close preview" }));
    expect(screen.queryByTitle("Preview of port 5173")).not.toBeInTheDocument();

    transport.forwardPreviewPort = vi.fn(async () => {
      throw new Error("Nothing in the agent sandbox listens on port 5173.");
    });
    await user.click(screen.getByRole("button", { name: /5173/ }));
    expect(
      await screen.findByText(/Could not open port 5173: Nothing in the agent sandbox listens/),
    ).toBeInTheDocument();
  });

  it("opens the preview by itself when the agent starts a new server, and closes it when it stops", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const transport = createFakeTransport();
    let ports: PreviewPort[] = [];
    transport.listPreviewPorts = vi.fn(async () => ports);
    transport.forwardPreviewPort = vi.fn(async () => "http://127.0.0.1:40001/");

    render(
      <StudioApp
        transport={transport}
        acpTransport={createFakeAcpTransport()}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );
    await user.type(screen.getByLabelText("ACP Bridge Token"), "fixture-secret");
    await user.click(screen.getByRole("button", { name: "Connect" }));
    await waitFor(() => expect(transport.listPreviewPorts).toHaveBeenCalled());

    ports = [{ sessionId: "sess-1", port: 8000, url: null }];
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4100);
    });
    expect(await screen.findByTitle("Preview of port 8000")).toHaveAttribute(
      "src",
      "http://127.0.0.1:40001/",
    );
    expect(screen.getByText(/The agent started a server on port 8000/)).toBeInTheDocument();

    ports = [];
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4100);
    });
    await waitFor(() => expect(screen.queryByTitle("Preview of port 8000")).not.toBeInTheDocument());
    expect(screen.getByText("The server on port 8000 stopped")).toBeInTheDocument();
    useRealTimersAfterPendingFrames();
  });

  it("shows Markdown rendered, with Edit, Split and Preview views", async () => {
    const user = userEvent.setup();
    const transport = createFakeTransport();
    transport.files.set("README.md", "# Demo\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\nSee [main](src/main.py).\n");
    const baseTree = await transport.listTree();
    transport.listTree = vi.fn(async () => [
      ...baseTree,
      { path: "README.md", name: "README.md", kind: "file" as const, size: 60, mtime_ns: 1 },
    ]);
    render(
      <StudioApp
        transport={transport}
        acpTransport={createFakeAcpTransport()}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );
    await user.type(screen.getByLabelText("ACP Bridge Token"), "fixture-secret");
    await user.click(screen.getByRole("button", { name: "Connect" }));
    await user.click(await screen.findByRole("button", { name: /README\.md/i }));

    // Opens rendered, without the source editor.
    await screen.findByRole("document", { name: "Markdown preview" });
    expect(screen.getByRole("heading", { level: 1, name: "Demo" })).toBeInTheDocument();
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(screen.queryByLabelText("Code Editor")).toBeNull();

    // Split: edits show up live in the preview.
    await user.click(screen.getByRole("button", { name: "Split" }));
    const editor = screen.getByLabelText("Code Editor");
    await user.clear(editor);
    await user.type(editor, "## Live title");
    expect(screen.getByRole("heading", { level: 2, name: "Live title" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Edit" }));
    expect(screen.queryByRole("document", { name: "Markdown preview" })).toBeNull();

    await user.keyboard("{Control>}{Shift>}v{/Shift}{/Control}");
    expect(await screen.findByRole("document", { name: "Markdown preview" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Preview" })).toHaveAttribute("aria-pressed", "true");

    // Non-Markdown tabs have no view toggle.
    await user.click(screen.getByRole("button", { name: "src" }));
    await user.click(screen.getByRole("button", { name: /main\.py/i }));
    await screen.findByLabelText("Code Editor");
    expect(screen.queryByRole("group", { name: "Markdown view" })).toBeNull();
  });

  it("opens the processes tray and stops a command the agent left running", async () => {
    const user = userEvent.setup();
    const transport = createFakeTransport();
    let running = true;
    transport.listSandboxActivity = vi.fn(async () => ({
      ports: running ? [{ sessionId: "sess-1", port: 8000, url: null }] : [],
      processes: [
        {
          sessionId: "sess-1",
          processId: "t1",
          command: "python3 -m http.server 8000",
          running,
          exitCode: running ? null : -15,
          elapsedSeconds: 30,
        },
      ],
    }));
    transport.stopProcess = vi.fn(async () => {
      running = false;
    });
    transport.readProcessLog = vi.fn(async () => ({
      text: "Serving HTTP on 0.0.0.0 port 8000",
      truncated: false,
      running: true,
      exitCode: null,
    }));

    render(
      <StudioApp
        transport={transport}
        acpTransport={createFakeAcpTransport()}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );
    await user.type(screen.getByLabelText("ACP Bridge Token"), "fixture-secret");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    await user.click(await screen.findByRole("button", { name: "Processes 1" }));
    await user.click(screen.getByRole("button", { name: "Stop python3 -m http.server 8000" }));
    expect(transport.stopProcess).toHaveBeenCalledWith("sess-1", "t1");
    expect(await screen.findByText("Stopped python3 -m http.server 8000")).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByRole("list", { name: "Background commands" })).toHaveTextContent("exit -15"),
    );
    expect(screen.queryByRole("list", { name: "Servers" })).not.toBeInTheDocument();
  });

  it("gives the agent the main area and opens a resizable file pane beside it", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <StudioApp
        transport={createFakeTransport()}
        acpTransport={createFakeAcpTransport()}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );
    await user.type(screen.getByLabelText("ACP Bridge Token"), "fixture-secret");
    await user.click(screen.getByRole("button", { name: "Connect" }));
    await screen.findByLabelText("Agent prompt");

    const editorColumn = container.querySelector(".studio-editor-column") as HTMLElement;
    expect(editorColumn).not.toBeVisible();
    expect(screen.queryByRole("separator", { name: "Resize file pane" })).not.toBeInTheDocument();

    await user.click(await screen.findByRole("button", { name: "src" }));
    await user.click(await screen.findByRole("button", { name: /main\.py/i }));
    await screen.findByLabelText("Code Editor");
    expect(editorColumn).toBeVisible();
    expect(editorColumn.style.flexBasis).toBe("40%");

    const handle = screen.getByRole("separator", { name: "Resize file pane" });
    handle.focus();
    await user.keyboard("{ArrowLeft}{ArrowLeft}");
    expect(editorColumn.style.flexBasis).toBe("44%");
    expect(handle).toHaveAttribute("aria-valuenow", "44");
    await user.keyboard("{Home}");
    expect(editorColumn.style.flexBasis).toBe("40%");
  });

  it("jumps to the prompt box with Ctrl+L from anywhere", async () => {
    const user = userEvent.setup();
    render(
      <StudioApp
        transport={createFakeTransport()}
        acpTransport={createFakeAcpTransport()}
        editorRenderer={(props) => <TestEditorWidget {...props} />}
        diffRenderer={(props) => <TestDiffWidget {...props} />}
        terminalWsFactory={FakeTerminalSocket as unknown as new (url: string) => WebSocketLike}
      />,
    );
    await user.type(screen.getByLabelText("ACP Bridge Token"), "fixture-secret");
    await user.click(screen.getByRole("button", { name: "Connect" }));
    await user.click(await screen.findByRole("button", { name: "src" }));
    await user.click(await screen.findByRole("button", { name: /main\.py/i }));
    await screen.findByLabelText("Code Editor");
    await user.keyboard("{Control>}l{/Control}");
    await waitFor(() => expect(screen.getByLabelText("Agent prompt")).toHaveFocus());
  });

  it("enforces zero browser token storage, native modals, or raw HTML injection in source files", () => {
    const sources = import.meta.glob<string>(
      ["../**/*.ts", "../**/*.tsx", "!../__tests__/**"],
      { query: "?raw", import: "default", eager: true },
    );
    const entries = Object.entries(sources);
    expect(entries.length).toBeGreaterThan(8);
    for (const [filePath, text] of entries) {
      expect(filePath).toBeTruthy();
      expect(text).not.toContain("localStorage");
      expect(text).not.toContain("sessionStorage");
      expect(text).not.toContain("dangerouslySetInnerHTML");
      expect(text).not.toContain(".innerHTML");
      expect(text).not.toContain(".outerHTML");
      expect(text).not.toContain("document.write");
      expect(text).not.toContain("window.alert");
      expect(text).not.toContain("window.confirm");
      expect(text).not.toContain("window.prompt");
    }
  });
});
