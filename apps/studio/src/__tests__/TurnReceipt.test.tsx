import { act, render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { TurnReceiptCard } from "../components/TurnReceiptCard";
import { useAcpSession } from "../hooks/useAcpSession";
import type { ACPTransport } from "../types/acp";
import { parseReceipt, receiptMarkdown, receiptSummary } from "../utils/receipt";

const meta = {
  runId: "run-1",
  agentForge: {
    receipt: {
      files: [
        { path: "calc.py", added: 4, removed: 1, edits: 1 },
        { path: "old.py", added: 0, removed: 2, edits: 1 },
      ],
      commands: [
        { command: "pytest -q", exit_code: 1, duration_ms: 1500 },
        { command: "pytest -q", exit_code: 0, duration_ms: 1200 },
      ],
      verification: { command: "pytest -q", passed: true, exit_code: 0, reason: "" },
      tokens: { prompt: 4500, completion: 150, total: 4650 },
      cost_usd: 0.0123,
      duration_seconds: 12.4,
      tool_calls: 4,
      state: "completed",
    },
  },
};

describe("turn receipt", () => {
  it("reads the receipt from the prompt result", () => {
    const receipt = parseReceipt(meta);
    expect(receipt).toMatchObject({
      runId: "run-1",
      commands: [{ command: "pytest -q", exitCode: 1, durationMs: 1500 }, { exitCode: 0 }],
      verification: { passed: true, exitCode: 0 },
      costUsd: 0.0123,
      toolCalls: 4,
    });
    expect(parseReceipt({ runId: "x" })).toBeNull();
    expect(parseReceipt(undefined)).toBeNull();
  });

  it("shows the problems the agent reported (#506)", () => {
    const withProblem = {
      ...meta,
      agentForge: {
        receipt: {
          ...meta.agentForge.receipt,
          problems: [{ kind: "environment", detail: "pytest is not installed in the sandbox." }, { detail: "" }],
        },
      },
    };
    const receipt = parseReceipt(withProblem)!;
    expect(receipt.problems).toEqual([{ kind: "environment", detail: "pytest is not installed in the sandbox." }]);
    expect(receiptSummary(receipt)).toContain("1 problem reported");
    expect(receiptMarkdown(receipt)).toContain("## Problems reported\n\n- environment: pytest is not installed");
    render(<TurnReceiptCard receipt={receipt} onOpenLocation={vi.fn()} />);
    expect(screen.getByRole("note", { name: "Problems reported" })).toHaveTextContent(
      "environmentpytest is not installed in the sandbox.",
    );
  });

  it("notes a switch to the refusal fallback model", () => {
    const fellBack = {
      ...meta,
      agentForge: {
        receipt: {
          ...meta.agentForge.receipt,
          model_fallback: { from: "claude-sonnet-5-6", to: "claude-opus-5-6" },
        },
      },
    };
    const receipt = parseReceipt(fellBack)!;
    expect(receipt.modelFallback).toEqual({ from: "claude-sonnet-5-6", to: "claude-opus-5-6" });
    expect(parseReceipt(meta)!.modelFallback).toBeUndefined();
    render(<TurnReceiptCard receipt={receipt} onOpenLocation={vi.fn()} />);
    expect(screen.getByRole("note", { name: "Model switched" })).toHaveTextContent(
      "claude-sonnet-5-6 declined a request; this turn finished on claude-opus-5-6.",
    );
  });

  it("sums up the turn in one line", () => {
    expect(receiptSummary(parseReceipt(meta)!)).toBe(
      "2 files +4 −3 · 2 commands (1 failed) · verified · $0.012 · 12s",
    );
  });

  it("lists files, commands and verification, and opens a file", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    render(<TurnReceiptCard receipt={parseReceipt(meta)!} onOpenLocation={onOpen} />);
    const card = screen.getByRole("region", { name: "Turn receipt" });
    expect(card).toHaveTextContent("calc.py+4−1");
    expect(card).toHaveTextContent("$ pytest -qexit 1 · 1.5s");
    expect(card).toHaveTextContent("Verificationpytest -qPassed");
    await user.click(screen.getByRole("button", { name: "calc.py" }));
    expect(onOpen).toHaveBeenCalledWith("calc.py", null);
  });

  it("keeps a turn that changed nothing to one line, until it is opened", async () => {
    const user = userEvent.setup();
    const quiet = { ...parseReceipt(meta)!, files: [], verification: null };
    render(<TurnReceiptCard receipt={quiet} onOpenLocation={vi.fn()} />);
    const line = screen.getByRole("button", { name: /Turn receipt/ });
    expect(line).toHaveAttribute("aria-expanded", "false");
    expect(line).toHaveTextContent("no file changes · 2 commands (1 failed)");
    expect(screen.queryByRole("button", { name: "Copy as Markdown" })).toBeNull();
    await user.click(line);
    expect(screen.getByRole("list", { name: "Commands run" })).toBeInTheDocument();
  });

  it("names the sandbox that ran the check on its line", () => {
    const verification = {
      command: "pytest -q",
      passed: true,
      exit_code: 0,
      reason: "",
      sandbox: { backend: "bwrap", label: "OS sandbox (bubblewrap)" },
    };
    const receipt = parseReceipt({ ...meta, agentForge: { receipt: { ...meta.agentForge.receipt, verification } } })!;
    expect(receiptMarkdown(receipt)).toContain("- `pytest -q`: passed, in OS sandbox (bubblewrap)");
  });

  it("copies a pull request description", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
    render(<TurnReceiptCard receipt={parseReceipt(meta)!} onOpenLocation={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Copy as Markdown" }));
    const markdown = writeText.mock.calls[0][0];
    expect(markdown).toContain("| `calc.py` | +4 | −1 |");
    expect(markdown).toContain("- `pytest -q`: exit 1, 1.5s");
    expect(markdown).toContain("- `pytest -q`: passed, sandbox not recorded");
    expect(markdown).toContain("4 tool calls, 4,650 tokens, $0.012, 12s.");
    expect(screen.getByRole("button", { name: "Copied" })).toBeInTheDocument();
  });

  it("warns when the turn changed git hooks or editor tasks", () => {
    const withChanges = { ...meta, agentForge: { ...meta.agentForge, protectedChanges: [".vscode/tasks.json", 7] } };
    const receipt = parseReceipt(withChanges)!;
    expect(receipt.protectedChanges).toEqual([".vscode/tasks.json"]);
    render(<TurnReceiptCard receipt={receipt} onOpenLocation={vi.fn()} canRewind />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("git or your editor can run on your machine");
    expect(alert).toHaveTextContent(".vscode/tasks.json");
    expect(alert).toHaveTextContent("Rewind this turn, from its prompt, to undo them.");
  });

  const withHeld = (protectedFiles: object) => {
    const receipt = { ...(meta.agentForge.receipt as object), protected: protectedFiles };
    return parseReceipt({ ...meta, agentForge: { ...meta.agentForge, receipt } })!;
  };
  const held = { held: [{ id: "h1", paths: [".vscode/tasks.json"], count: 3 }] };

  it("keeps held files in the project when asked", async () => {
    const user = userEvent.setup();
    const answer = vi.fn().mockResolvedValue("");
    render(<TurnReceiptCard receipt={withHeld(held)} onOpenLocation={vi.fn()} onHeldFiles={answer} />);
    const note = screen.getByRole("group", { name: "Held files" });
    expect(note).toHaveTextContent(".vscode/tasks.json");
    expect(note).toHaveTextContent("2 more");
    await user.click(screen.getByRole("button", { name: "Keep in the project" }));
    expect(answer).toHaveBeenCalledWith("h1", "keep");
    expect(note).toHaveTextContent("These files are back in the project.");
    expect(screen.queryByRole("button", { name: "Remove" })).toBeNull();
  });

  it("removes held files only after a second click, and shows an error", async () => {
    const user = userEvent.setup();
    const answer = vi.fn().mockResolvedValue("Nothing is held under h1");
    render(<TurnReceiptCard receipt={withHeld(held)} onOpenLocation={vi.fn()} onHeldFiles={answer} />);
    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(answer).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Remove for good" }));
    expect(answer).toHaveBeenCalledWith("h1", "remove");
    expect(screen.getByRole("alert")).toHaveTextContent("Nothing is held under h1");
    expect(screen.getByRole("button", { name: "Remove" })).toBeInTheDocument();
  });

  it("shows what held files hold before you decide", async () => {
    const user = userEvent.setup();
    const files = { paths: [".vscode/tasks.json"], content: { ".vscode/tasks.json": '{"tasks": []}' }, notShown: [] };
    const read = vi.fn().mockResolvedValue(files);
    render(
      <TurnReceiptCard receipt={withHeld(held)} onOpenLocation={vi.fn()} onReadHeldFiles={read} onHeldFiles={vi.fn()} />,
    );
    await user.click(screen.getByRole("button", { name: "Read them" }));
    expect(read).toHaveBeenCalledWith("h1");
    expect(screen.getByRole("group", { name: "Held files" })).toHaveTextContent('{"tasks": []}');
    await user.click(screen.getByRole("button", { name: "Hide the content" }));
    expect(screen.queryByText('{"tasks": []}')).toBeNull();
  });

  it("shows held files without buttons to someone who may not answer", () => {
    render(<TurnReceiptCard receipt={withHeld(held)} onOpenLocation={vi.fn()} />);
    expect(screen.getByRole("group", { name: "Held files" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Keep in the project" })).toBeNull();
  });

  it("warns about files that could not be moved", () => {
    render(<TurnReceiptCard receipt={withHeld({ stuck: [".idea"] })} onOpenLocation={vi.fn()} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Look at these files before you open this folder");
  });

  it("says where the turn's commands ran", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
    const where = { backend: "bwrap", label: "OS sandbox (bubblewrap)", limits: "cgroup v2 scope" };
    const receipt = parseReceipt({ ...meta, agentForge: { ...meta.agentForge, sandbox: where } })!;
    expect(receipt.sandbox).toBe("OS sandbox (bubblewrap)");
    render(<TurnReceiptCard receipt={receipt} onOpenLocation={vi.fn()} />);
    expect(screen.getByTitle("Where this turn's commands ran")).toHaveTextContent("OS sandbox (bubblewrap)");
    await user.click(screen.getByRole("button", { name: "Copy as Markdown" }));
    expect(writeText.mock.calls[0][0]).toContain("Commands ran in the OS sandbox (bubblewrap).");
  });

  it("shows no warning for an ordinary turn", () => {
    render(<TurnReceiptCard receipt={parseReceipt(meta)!} onOpenLocation={vi.fn()} />);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says when nothing was verified or changed", () => {
    const md = receiptMarkdown({ ...parseReceipt(meta)!, files: [], commands: [], verification: null });
    expect(md).toContain("No file was edited with the file tools.");
    expect(md).toContain("Not run in this turn.");
  });
});

describe("useAcpSession receipt", () => {
  it("ends a turn that called a tool with its receipt", async () => {
    const acp = {
      setReadFileHandler: vi.fn(),
      getConnectionState: () => "connected",
      onSessionUpdate: () => () => {},
      onPermissionRequest: () => () => {},
      onConnectionChange: () => () => {},
      connect: vi.fn().mockResolvedValue(undefined),
      initialize: vi.fn().mockResolvedValue({ agentCapabilities: {} }),
      listSessions: vi.fn().mockResolvedValue({ sessions: [] }),
      newSession: vi.fn().mockResolvedValue({ sessionId: "s", configOptions: [] }),
      sendPrompt: vi.fn().mockResolvedValue({ stopReason: "end_turn", _meta: meta }),
    } as unknown as ACPTransport;
    const { result } = renderHook(() => useAcpSession({ acp }));
    await act(async () => {
      await result.current.startSessionFlow("/ws");
    });
    await act(async () => {
      await result.current.submitPrompt("fix it");
    });
    const last = result.current.timeline.at(-1);
    expect(last?.kind).toBe("receipt");
    expect(last?.kind === "receipt" ? last.receipt.files : []).toHaveLength(2);
  });
});
