import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { batchSentence, ThreadBatchBar, threadsToApply } from "../components/ThreadBatchBar";
import { ThreadUpdate } from "../components/SuperAgentPanel";
import type { SuperThread, ThreadBatch } from "../types/workspace";

const LOCAL = { git: true, remote: "", branch: "main" };

function thread(id: string, over: Partial<SuperThread> = {}): SuperThread {
  return {
    id,
    title: `Thread ${id}`,
    status: "ready",
    live: false,
    checked: true,
    unchecked: false,
    branch: `agent-forge/super/${id}`,
    detail: "",
    finished_at: 1,
    started_at: 1,
    ...over,
  } as SuperThread;
}

function batch(over: Partial<ThreadBatch> = {}): ThreadBatch {
  return {
    state: "done",
    detail: "Applied 2 threads to your files, not committed.",
    output: "",
    check_failed: false,
    thread_ids: ["a", "b"],
    applied: ["a", "b"],
    resolving: [],
    stamp: 1,
    can_undo: true,
    ...over,
  };
}

describe("threadsToApply", () => {
  it("takes finished work only, and nothing when pull requests are the way in", () => {
    const threads = [
      thread("a"),
      thread("b", { status: "running", live: true }),
      thread("c", { swarm_id: "s1" }),
      thread("d", { pr_url: "https://github.com/o/r/pull/1" }),
      thread("e", { status: "answered" as SuperThread["status"], branch: "" }),
    ];
    expect(threadsToApply(threads, LOCAL).map((t) => t.id)).toEqual(["a"]);
    expect(threadsToApply(threads, { git: false, remote: "", branch: "" }).map((t) => t.id)).toEqual(["a"]);
    expect(threadsToApply(threads, { ...LOCAL, remote: "github" })).toEqual([]);
    expect(threadsToApply(threads, null)).toEqual([]);
  });

  it("says how much of the work a check proved", () => {
    expect(batchSentence([thread("a"), thread("b"), thread("c", { checked: false })])).toBe("3 threads finished, 2 checked");
    expect(batchSentence([thread("a"), thread("b")])).toBe("2 threads finished, all checked");
    expect(batchSentence([thread("a", { checked: false })])).toBe("1 thread finished, not checked");
  });
});

describe("ThreadBatchBar", () => {
  it("applies and reviews every finished thread with one click", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const onReview = vi.fn();
    const ready = [thread("a"), thread("b")];
    render(<ThreadBatchBar ready={ready} busy={false} onApply={onApply} onReview={onReview} />);
    await user.click(screen.getByRole("button", { name: "Review" }));
    expect(onReview).toHaveBeenCalledWith(ready);
    await user.click(screen.getByRole("button", { name: "Apply all" }));
    expect(onApply).toHaveBeenCalledWith(["a", "b"]);
  });

  it("follows the check, and offers no second Apply meanwhile", () => {
    render(
      <ThreadBatchBar
        ready={[thread("a")]}
        batch={batch({ state: "working", detail: "Checking the combined result with make test", can_undo: false })}
        busy={false}
        onApply={vi.fn()}
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("Checking the combined result with make test");
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("shows why nothing was applied, and applies anyway only when asked", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const failed = batch({
      state: "failed",
      detail: "Nothing was applied: 2 threads together with your files did not pass make test.",
      output: "1 failed",
      check_failed: true,
      applied: [],
      can_undo: false,
    });
    const { rerender } = render(
      <ThreadBatchBar ready={[thread("a"), thread("b")]} batch={failed} busy={false} onApply={onApply} />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Nothing was applied");
    expect(screen.getByText("1 failed")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Apply anyway" }));
    expect(onApply).toHaveBeenCalledWith(["a", "b"], true);
    // Once those threads are gone, the failure is old news.
    rerender(<ThreadBatchBar ready={[thread("z")]} batch={failed} busy={false} onApply={onApply} />);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("undoes the last batch", async () => {
    const user = userEvent.setup();
    const onUndo = vi.fn();
    render(<ThreadBatchBar ready={[]} batch={batch()} busy={false} onApply={vi.fn()} onUndo={onUndo} />);
    expect(screen.getByRole("status")).toHaveTextContent("Applied 2 threads to your files, not committed.");
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(onUndo).toHaveBeenCalledOnce();
  });
});

describe("ThreadUpdate", () => {
  it("offers Undo and the applied changes only in the chat whose threads were applied", async () => {
    const user = userEvent.setup();
    const onReviewAll = vi.fn();
    const applied = ["a", "b"].map((id) =>
      thread(id, { chat_id: "now", status: "merged", landed: "applied", branch: "" }),
    );
    const view = (chatId: string) => (
      <ThreadUpdate
        threads={[...applied, thread("z", { chat_id: "other", status: "running", live: true })]}
        chatId={chatId}
        busy={false}
        integrations={{}}
        actions={() => ({ onOpen: vi.fn(), folder: LOCAL })}
        folder={LOCAL}
        batch={batch()}
        onApplyAll={vi.fn()}
        onReviewAll={onReviewAll}
        onUndoApply={vi.fn()}
      />
    );
    const { rerender } = render(view("now"));
    await user.click(screen.getByRole("button", { name: "See changes" }));
    expect(onReviewAll.mock.calls[0][0].map((t: SuperThread) => t.id)).toEqual(["a", "b"]);
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();
    rerender(view("other"));
    expect(screen.queryByRole("button", { name: "Undo" })).not.toBeInTheDocument();
  });

  it("applies this chat's threads and an earlier chat's only once they are shown", async () => {
    const user = userEvent.setup();
    const onApplyAll = vi.fn();
    render(
      <ThreadUpdate
        threads={[thread("a", { chat_id: "now" }), thread("b", { chat_id: "now" }), thread("old", { chat_id: "before" })]}
        chatId="now"
        busy={false}
        integrations={{}}
        actions={() => ({ onOpen: vi.fn(), folder: LOCAL })}
        folder={LOCAL}
        onApplyAll={onApplyAll}
      />,
    );
    expect(screen.queryByText(/ready, to open a PR/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Apply all" }));
    expect(onApplyAll).toHaveBeenCalledWith(["a", "b"]);
    // Once they are on screen, one click takes them too.
    await user.click(screen.getByRole("button", { name: "Show them" }));
    await user.click(screen.getByRole("button", { name: "Apply all" }));
    expect(onApplyAll).toHaveBeenLastCalledWith(["a", "b", "old"]);
  });
});
