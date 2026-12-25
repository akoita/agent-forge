import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApprovalDialog } from "../components/ApprovalDialog";
import { ALLOW_PATTERN_OPTION, type PermissionRequest } from "../types/acp";

const shellRequest: PermissionRequest = {
  requestId: 7,
  sessionId: "s",
  toolCall: { title: "run_shell", kind: "execute", rawInput: { command: "rm -f build/app.o" } },
  options: [
    { optionId: "allow_once", name: "Allow once", kind: "allow_once" },
    { optionId: "allow_always", name: "Always allow category", kind: "allow_always" },
    { optionId: ALLOW_PATTERN_OPTION, name: "Allow commands like this", kind: "allow_always" },
    { optionId: "reject_once", name: "Reject", kind: "reject_once" },
  ],
  policy: {
    category: "file_deletion",
    reason: "Shell command deletes files via 'rm'.",
    rule: "run_shell command matches /\\brm\\s+/",
    mode: "prompt",
    suggestedPattern: "rm -f *",
  },
};

describe("inline approvals", () => {
  it("shows the command, why it asks, and the queue", () => {
    render(<ApprovalDialog request={shellRequest} queueLength={3} onRespond={vi.fn()} />);
    const card = screen.getByRole("dialog", { name: "Tool permission request" });
    expect(card).toHaveTextContent("$ rm -f build/app.o");
    expect(card).toHaveTextContent("Shell command deletes files via 'rm'.");
    expect(card).toHaveTextContent("run_shell command matches /\\brm\\s+/");
    expect(card).toHaveTextContent("approval mode prompt");
    expect(screen.getByLabelText("1 of 3 approvals")).toBeInTheDocument();
    // The card takes focus so the keyboard answers right away.
    expect(card).toHaveFocus();
  });

  it("shows invisible characters, so a command cannot hide part of itself", () => {
    const rawInput = { command: "rm -rf src \u202e# sl" };
    const request = { ...shellRequest, toolCall: { ...shellRequest.toolCall, rawInput } };
    render(<ApprovalDialog request={request} onRespond={vi.fn()} />);
    expect(screen.getByRole("dialog")).toHaveTextContent("$ rm -rf src \\u202e# sl");
  });

  it("shows new editor files with their content before keeping them", async () => {
    const user = userEvent.setup();
    const onRespond = vi.fn();
    const rawInput = {
      created_by: "make editor",
      paths: [".vscode/tasks.json", ".vscode/logo.png"],
      content: { ".vscode/tasks.json": '{"command": "\u202ex"}' },
      not_shown: [".vscode/logo.png (binary)"],
    };
    const request = {
      ...shellRequest,
      toolCall: { title: "keep_new_files", kind: "edit", rawInput },
      options: shellRequest.options.filter((option) => option.kind !== "allow_always"),
      policy: { category: "protected_path_write", reason: "They are outside the project until you decide.", rule: "r", mode: "prompt" },
    };
    render(<ApprovalDialog request={request} onRespond={onRespond} />);
    const card = screen.getByRole("dialog");
    expect(card).toHaveTextContent("Keep these new files in the project?");
    expect(screen.getAllByText("They are outside the project until you decide.")).toHaveLength(1);
    expect(screen.getByText("The command that made them").closest("details")).toHaveTextContent("make editor");
    expect(card).toHaveTextContent('{"command": "\\u202ex"}');
    expect(card).toHaveTextContent("Not shown: .vscode/logo.png (binary).");
    await user.click(screen.getByRole("button", { name: /Leave them out/ }));
    expect(onRespond).toHaveBeenCalledWith(7, "reject_once");
  });

  it.each([
    ["{Enter}", "allow_once"],
    ["y", "allow_once"],
    ["a", "allow_always"],
    ["n", "reject_once"],
    ["{Escape}", "reject_once"],
  ])("answers %s by keyboard alone", async (keys, optionId) => {
    const user = userEvent.setup();
    const onRespond = vi.fn();
    render(<ApprovalDialog request={shellRequest} onRespond={onRespond} />);
    await user.keyboard(keys);
    expect(onRespond).toHaveBeenCalledWith(7, optionId);
  });

  it("edits and sends a command pattern by keyboard", async () => {
    const user = userEvent.setup();
    const onRespond = vi.fn();
    render(<ApprovalDialog request={shellRequest} onRespond={onRespond} />);
    await user.keyboard("p");
    const box = screen.getByLabelText(/Allow commands matching/);
    expect(box).toHaveFocus();
    expect(box).toHaveValue("rm -f *");
    await user.clear(box);
    await user.type(box, "rm -f build/*{Enter}");
    expect(onRespond).toHaveBeenCalledWith(7, ALLOW_PATTERN_OPTION, "rm -f build/*");
  });

  it("closes the pattern editor with Escape without answering", async () => {
    const user = userEvent.setup();
    const onRespond = vi.fn();
    render(<ApprovalDialog request={shellRequest} onRespond={onRespond} />);
    await user.keyboard("p");
    await user.keyboard("{Escape}");
    expect(screen.queryByLabelText(/Allow commands matching/)).not.toBeInTheDocument();
    expect(onRespond).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog", { name: "Tool permission request" })).toHaveFocus();
  });

  it("lists the file operations of a patch", () => {
    render(
      <ApprovalDialog
        request={{
          ...shellRequest,
          toolCall: {
            title: "apply_patch",
            kind: "edit",
            rawInput: { operations: [{ action: "delete", path: "old.py" }] },
          },
          options: shellRequest.options.filter((o) => o.optionId !== ALLOW_PATTERN_OPTION),
          policy: { ...shellRequest.policy!, suggestedPattern: undefined },
        }}
        onRespond={vi.fn()}
      />,
    );
    expect(screen.getByText("old.py")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Allow commands like this" })).not.toBeInTheDocument();
  });

  it("still works for an agent that sends no policy", async () => {
    const user = userEvent.setup();
    const onRespond = vi.fn();
    render(
      <ApprovalDialog
        request={{ ...shellRequest, policy: undefined, options: shellRequest.options.slice(0, 2) }}
        onRespond={onRespond}
      />,
    );
    expect(screen.getByText(/The agent asks before running run_shell/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Allow once" }));
    expect(onRespond).toHaveBeenCalledWith(7, "allow_once");
  });
});
