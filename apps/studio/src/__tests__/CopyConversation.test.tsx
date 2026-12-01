import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { AgentPanel } from "../components/AgentPanel";
import type { TimelineEntry } from "../hooks/useAcpSession";
import { conversationMarkdown } from "../utils/conversation";

const timeline: TimelineEntry[] = [
  { kind: "user", id: "u-1", text: "merge" },
  { kind: "thought", id: "th-1", text: "thinking" },
  {
    kind: "tool",
    id: "t-1",
    toolCallId: "call-1",
    title: "integrate_thread",
    toolKind: "other",
    status: "completed",
    content: [],
    locations: [],
  },
  { kind: "assistant", id: "a-1", text: "The merge is **blocked**." },
];

function renderPanel() {
  return render(
    <AgentPanel
      connected
      connectionState="connected"
      sessions={[]}
      activeSessionId="sess_1"
      configOptions={[]}
      availableCommands={[]}
      planEntries={[]}
      timeline={timeline}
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
      assistantLabel="Super-Agent"
    />,
  );
}

describe("copying conversation content", () => {
  it("builds Markdown with speakers and tool lines, without thoughts", () => {
    const md = conversationMarkdown(timeline, "Super-Agent");
    expect(md).toBe(
      "**You:**\n\nmerge\n\n_integrate_thread (completed)_\n\n**Super-Agent:**\n\nThe merge is **blocked**.",
    );
  });

  it("copies one message or the whole chat", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
    renderPanel();
    const perMessage = screen.getAllByRole("button", { name: "Copy message" });
    expect(perMessage).toHaveLength(2);
    await user.click(perMessage[1]);
    expect(writeText).toHaveBeenLastCalledWith("The merge is **blocked**.");
    expect(screen.getByRole("button", { name: "Copied" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Copy the whole conversation as Markdown" }));
    expect(writeText).toHaveBeenLastCalledWith(conversationMarkdown(timeline, "Super-Agent"));
  });
});
