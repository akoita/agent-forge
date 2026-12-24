import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApprovalDialog } from "../components/ApprovalDialog";
import type { ToolCallEntry } from "../components/ToolCallCard";
import type { PermissionRequest } from "../types/acp";
import { headline, summarizeSteps } from "../utils/toolSummary";

const request: PermissionRequest = {
  requestId: 9,
  sessionId: "s",
  toolCall: {
    title: "mcp__github__issue_write",
    kind: "edit",
    rawInput: { method: "create", title: "Crash", body: "Line one\nHidden\u200b text", labels: ["bug", "needs info"] },
  },
  options: [
    { optionId: "allow_once", name: "Allow once", kind: "allow_once" },
    { optionId: "reject_once", name: "Reject", kind: "reject_once" },
  ],
  policy: {
    category: "connection_change",
    reason: "Change something in github (octo/app): issue_write",
    rule: "",
    mode: "auto",
  },
};

describe("approving a change in a connected service", () => {
  it("shows where it goes and its full text, with hidden characters made visible", async () => {
    const user = userEvent.setup();
    const onRespond = vi.fn();
    render(<ApprovalDialog request={request} onRespond={onRespond} />);
    const card = screen.getByRole("dialog", { name: "Service change request" });
    expect(card).toHaveTextContent("Change something in github (octo/app)?");
    expect(card).toHaveTextContent("issue_write");
    expect(card).toHaveTextContent("Hidden\\u200b text");
    expect(card).toHaveTextContent("bug 'needs info'");
    await user.click(screen.getByRole("button", { name: "Don't send" }));
    expect(onRespond).toHaveBeenLastCalledWith(9, "reject_once");
    await user.click(screen.getByRole("button", { name: "Send" }));
    expect(onRespond).toHaveBeenLastCalledWith(9, "allow_once");
  });

  it("shows a command-line tool's command as one line, with Run", () => {
    const command = {
      ...request,
      toolCall: { title: "cli__gh__run", kind: "other", rawInput: { args: ["issue", "create", "--title", "It's slow"] } },
      policy: { ...request.policy!, reason: "Run gh on your computer, outside the sandbox: /usr/bin/gh" },
    };
    render(<ApprovalDialog request={command} onRespond={vi.fn()} />);
    const card = screen.getByRole("dialog");
    expect(card).toHaveTextContent("Run gh on your computer, outside the sandbox?");
    expect(card).toHaveTextContent(`issue create --title 'It'"'"'s slow'`);
    expect(screen.getByRole("button", { name: "Don't run" })).toBeInTheDocument();
  });

  it("names private details and marks them in the text", () => {
    const leaking = {
      ...request,
      toolCall: { ...request.toolCall, rawInput: { body: "cd /home/zelda/app\non zelda-xps" } },
      policy: {
        ...request.policy!,
        privateDetails: [
          { label: "a home folder", text: "/home/zelda" },
          { label: "this computer's name", text: "zelda-xps" },
        ],
      },
    };
    const { container } = render(<ApprovalDialog request={leaking} onRespond={vi.fn()} />);
    expect(screen.getByRole("note")).toHaveTextContent("a home folder, this computer's name");
    expect([...container.querySelectorAll("mark")].map((el) => el.textContent)).toEqual(["/home/zelda", "zelda-xps"]);
    expect(container.querySelector("dd")).toHaveTextContent("cd /home/zelda/app on zelda-xps");
  });

  it("does not take the keyboard from someone who is typing", async () => {
    const user = userEvent.setup();
    const onRespond = vi.fn();
    const page = (asks: boolean) => (
      <>
        <textarea aria-label="prompt" />
        {asks ? <ApprovalDialog request={request} onRespond={onRespond} /> : null}
      </>
    );
    const view = render(page(false));
    await user.type(screen.getByLabelText("prompt"), "and wh");
    view.rerender(page(true));
    expect(screen.getByLabelText("prompt")).toHaveFocus();
    await user.keyboard("y{Enter}");
    expect(onRespond).not.toHaveBeenCalled();
  });

  it("names the service in the timeline instead of calling it an edit", () => {
    const entry = { title: "mcp__github__issue_write", toolKind: "edit", status: "completed", content: [], locations: [] };
    const step = entry as unknown as ToolCallEntry;
    expect(headline(step)).toMatchObject({ verb: "Used", subject: "github: issue write" });
    expect(summarizeSteps([step])).toBe("Used github");
    const command = { ...entry, title: "cli__gh__read", rawInput: { args: ["issue", "list"] } } as unknown as ToolCallEntry;
    expect(headline(command)).toMatchObject({ verb: "Used", subject: "gh: issue list" });
  });
});
