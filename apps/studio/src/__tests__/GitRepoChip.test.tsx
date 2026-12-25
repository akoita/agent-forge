import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { countChanges, GitRepoChip, timeAgo } from "../components/GitRepoChip";
import type { GitStatusResponse } from "../types/workspace";

const github: GitStatusResponse = {
  is_repo: true,
  branch: "feat/git-info",
  upstream: "origin/feat/git-info",
  ahead: 2,
  behind: 1,
  head: { sha: "abcdef1234567", short_sha: "abcdef1", subject: "feat: show git info", time: null },
  remote: {
    name: "origin",
    url: "git@github.com:akoita/agent-forge.git",
    host: "github.com",
    kind: "github",
    path: "akoita/agent-forge",
    web_url: "https://github.com/akoita/agent-forge",
    links: {
      repo: "https://github.com/akoita/agent-forge",
      branch: "https://github.com/akoita/agent-forge/tree/feat/git-info",
      pulls: "https://github.com/akoita/agent-forge/pulls?q=is:pr%20head:feat/git-info",
      new_pull: "https://github.com/akoita/agent-forge/compare/feat/git-info?expand=1",
      commit: "https://github.com/akoita/agent-forge/commit/abcdef1234567",
    },
  },
  entries: [
    { index: "M", worktree: " ", path: "src/a.ts" },
    { index: " ", worktree: "M", path: "src/b.ts" },
    { index: "?", worktree: "?", path: "notes.md" },
  ],
};

describe("GitRepoChip", () => {
  it("shows the branch, sync counts and a dirty mark in the top bar", () => {
    render(<GitRepoChip status={github} />);
    const chip = screen.getByRole("button", { name: /feat\/git-info/ });
    expect(chip).toHaveAttribute("title", expect.stringContaining("2 commits to push"));
    expect(screen.getByLabelText("2 to push")).toBeInTheDocument();
    expect(screen.getByLabelText("1 to pull")).toBeInTheDocument();
    expect(screen.getByLabelText("3 uncommitted")).toBeInTheDocument();
  });

  it("opens a card with changes, the last commit and host links", async () => {
    const onOpenFile = vi.fn();
    const onCheck = vi.fn().mockResolvedValue("");
    render(<GitRepoChip status={github} onOpenFile={onOpenFile} onCheck={onCheck} />);
    await userEvent.click(screen.getByRole("button", { name: /feat\/git-info/ }));
    expect(onCheck).toHaveBeenCalledOnce();
    const card = screen.getByRole("dialog", { name: "Git repository" });
    expect(card).toHaveTextContent("tracks origin/feat/git-info");
    expect(card).toHaveTextContent("2 commits to push");
    expect(card).toHaveTextContent("3 files: 1 staged, 1 changed, 1 new");
    expect(screen.getByRole("link", { name: /New pull request/ })).toHaveAttribute(
      "href",
      "https://github.com/akoita/agent-forge/compare/feat/git-info?expand=1",
    );
    expect(screen.getByRole("link", { name: "abcdef1" })).toHaveAttribute("href", github.remote!.links.commit);
    await userEvent.click(screen.getByRole("button", { name: "src/b.ts" }));
    expect(onOpenFile).toHaveBeenCalledWith("src/b.ts");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("asks the remote when it opens, says why it could not, and updates a branch that is only behind", async () => {
    const onCheck = vi.fn().mockResolvedValue("Could not check origin for newer commits: it could not be reached.");
    const onUpdate = vi.fn();
    render(<GitRepoChip status={{ ...github, branch: "main", ahead: 0, behind: 21 }} onCheck={onCheck} onUpdate={onUpdate} />);
    await userEvent.click(screen.getByRole("button", { name: /main/ }));
    expect(await screen.findByText(/it could not be reached/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Update main" }));
    expect(onUpdate).toHaveBeenCalledOnce();
  });

  it("counts the changes made here that reached main, and lists them on demand", async () => {
    const changes = Array.from({ length: 7 }, (_, n) => ({
      kind: n ? ("session" as const) : ("thread" as const),
      id: `s${n}`,
      title: `Change ${n}`,
      date: `2026-12-${20 - n}T10:00:00+00:00`,
      commit: `${n}234567890`,
    }));
    const loadMerged = vi.fn().mockResolvedValue({ count: 7, branch: "main", changes, not_pulled: 1, note: "" });
    render(<GitRepoChip status={github} loadMerged={loadMerged} />);
    expect(loadMerged).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: /feat\/git-info/ }));
    const section = await screen.findByRole("region", { name: "Merged with Agent Forge" });
    expect(await within(section).findByText("7 changes on main")).toBeInTheDocument();
    expect(within(section).getAllByRole("listitem")).toHaveLength(5);
    expect(section).toHaveTextContent("1 more pull request was merged. Pull main to count it.");
    await userEvent.click(within(section).getByRole("button", { name: "Show all 7" }));
    expect(within(section).getAllByRole("listitem")).toHaveLength(7);
  });

  it("says what counts when nothing was merged yet, and when the count fails", async () => {
    const none = { count: 0, branch: "main", changes: [], not_pulled: 0, note: "" };
    const { unmount } = render(<GitRepoChip status={github} loadMerged={vi.fn().mockResolvedValue(none)} />);
    await userEvent.click(screen.getByRole("button", { name: /feat\/git-info/ }));
    expect(await screen.findByText("None yet. A change counts once it is on main.")).toBeInTheDocument();
    unmount();
    render(<GitRepoChip status={github} loadMerged={vi.fn().mockRejectedValue(new Error("x"))} />);
    await userEvent.click(screen.getByRole("button", { name: /feat\/git-info/ }));
    expect(await screen.findByText("Could not count them.")).toBeInTheDocument();
  });

  it("shows this month's cost, requests and rollbacks", async () => {
    const report = {
      month: "2026-12",
      branch: "main",
      verified: 4,
      unverified: 1,
      failed: 0,
      merged: 3,
      cost_usd: 6,
      cost_per_verified_change_usd: 1.5,
      unpriced_tokens: 0,
      interruptions: 5,
      answered: 4,
      waiting_minutes: 150,
      still_waiting: 1,
      rollbacks: [{ id: "t1", title: "Fix", commit: "abc", reverted_by: "def", date: "2026-12-20T10:00:00+00:00" }],
      notes: ["A note."],
    };
    const { unmount } = render(<GitRepoChip status={github} loadFactory={vi.fn().mockResolvedValue(report)} />);
    await userEvent.click(screen.getByRole("button", { name: /feat\/git-info/ }));
    const section = await screen.findByRole("region", { name: "This month" });
    expect(await within(section).findByText("4, 1 not verified")).toBeInTheDocument();
    expect(section).toHaveTextContent("$6.00, $1.50 per verified change");
    expect(section).toHaveTextContent("5 times, waited 2.5 h in all, 1 still waiting");
    expect(section).toHaveTextContent("Rollbacks1");
    expect(section).toHaveTextContent("A note.");
    unmount();
    render(<GitRepoChip status={github} loadFactory={vi.fn().mockRejectedValue(new Error("x"))} />);
    await userEvent.click(screen.getByRole("button", { name: /feat\/git-info/ }));
    expect(await screen.findByText("Could not read this month's numbers.")).toBeInTheDocument();
  });

  it("offers no update when both sides have new commits", async () => {
    render(<GitRepoChip status={github} onCheck={vi.fn().mockResolvedValue("")} onUpdate={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: /feat\/git-info/ }));
    expect(await screen.findByText(/choose merge or rebase/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Update/ })).not.toBeInTheDocument();
  });

  it("explains a branch that is not pushed and a clean tree", async () => {
    const status: GitStatusResponse = {
      ...github,
      upstream: "",
      ahead: 0,
      behind: 0,
      entries: [],
      remote: { ...github.remote!, links: { repo: github.remote!.web_url } },
    };
    render(<GitRepoChip status={status} />);
    await userEvent.click(screen.getByRole("button", { name: /feat\/git-info/ }));
    const card = screen.getByRole("dialog");
    expect(card).toHaveTextContent("Not pushed to origin yet.");
    expect(card).toHaveTextContent("The working tree is clean.");
    expect(screen.queryByRole("link", { name: /Pull requests/ })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Repository/ })).toBeInTheDocument();
  });

  it("names a detached HEAD by its commit and closes on Escape", async () => {
    render(<GitRepoChip status={{ ...github, branch: "", detached: true, upstream: "" }} />);
    await userEvent.click(screen.getByRole("button", { name: /abcdef1/ }));
    expect(screen.getByRole("dialog")).toHaveTextContent("Detached at abcdef1");
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

describe("git helpers", () => {
  it("counts staged, changed, new and conflicted files", () => {
    expect(
      countChanges([
        { index: "M", worktree: "M", path: "a" },
        { index: "U", worktree: "U", path: "b" },
        { index: "?", worktree: "?", path: "c" },
      ]),
    ).toEqual({ staged: 1, changed: 1, untracked: 1, conflicted: 1 });
  });

  it("formats commit age", () => {
    const now = 1_000_000_000_000;
    expect(timeAgo(now / 1000 - 30, now)).toBe("just now");
    expect(timeAgo(now / 1000 - 3 * 3600, now)).toBe("3 hours ago");
    expect(timeAgo(now / 1000 - 86400, now)).toBe("1 day ago");
  });
});
