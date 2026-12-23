import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { relativeTime, sessionStatus } from "../components/SessionRow";
import { SessionSidebar } from "../components/SessionSidebar";
import { alertText, badgedTitle } from "../hooks/useSessionAlerts";
import type { SessionInfo } from "../types/acp";

const NOW = Date.parse("2026-12-07T12:00:00Z");

const sessions: SessionInfo[] = [
  {
    sessionId: "s1",
    cwd: "/repo",
    title: "Add a health endpoint",
    updatedAt: "2026-12-07T11:55:00Z",
    _meta: { turnCount: 3, outcome: "verified" },
  },
  {
    sessionId: "s2",
    cwd: "/repo",
    title: "Fork of Add a health endpoint",
    updatedAt: "2026-12-07T09:00:00Z",
    _meta: { turnCount: 1, outcome: "failed", forkedFrom: "s1" },
  },
  { sessionId: "s3", cwd: "/repo", title: "Fix login", updatedAt: null, _meta: { turnCount: 0 } },
];

function renderSidebar(overrides: Partial<Parameters<typeof SessionSidebar>[0]> = {}) {
  const props = {
    sessions,
    activeSessionId: "s1",
    workingSessionIds: [] as string[],
    waitingSessionIds: [],
    connected: true,
    onSelect: vi.fn(),
    onNew: vi.fn(),
    onRename: vi.fn(async () => true),
    onClose: vi.fn(),
    ...overrides,
  };
  render(<SessionSidebar {...props} />);
  return props;
}

describe("SessionSidebar", () => {
  it("archives, moves and deletes from a row's menu, and asks before deleting", async () => {
    const user = userEvent.setup();
    const props = renderSidebar({ onArchive: vi.fn(), onDelete: vi.fn(), onMove: vi.fn(), ownFolders: true });
    const pick = async (name: RegExp) => {
      await user.click(screen.getByRole("button", { name: "More for Fix login" }));
      await user.click(screen.getByRole("menuitem", { name }));
    };
    await pick(/^Archive/);
    expect(props.onArchive).toHaveBeenCalledWith("s3", true);
    await pick(/^Move to a project/);
    expect(props.onMove).toHaveBeenCalledWith("s3");

    await pick(/^Delete/);
    expect(props.onDelete).not.toHaveBeenCalled();
    let question = screen.getByRole("group", { name: "Delete Fix login?" });
    expect(question).toHaveTextContent("Its messages and its files are removed for good.");
    await user.click(within(question).getByRole("button", { name: "Keep" }));
    expect(props.onDelete).not.toHaveBeenCalled();
    await pick(/^Delete/);
    question = screen.getByRole("group", { name: "Delete Fix login?" });
    await user.click(within(question).getByRole("button", { name: "Delete" }));
    expect(props.onDelete).toHaveBeenCalledWith("s3");
  });

  it("keeps archived sessions apart, finds them in a search and restores them", async () => {
    const user = userEvent.setup();
    const put = { ...sessions[2], _meta: { turnCount: 2, archived: true } };
    const props = renderSidebar({ sessions: [sessions[0], put], onArchive: vi.fn() });
    expect(screen.queryByText("Fix login")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^Archived/ }));
    expect(screen.getByText("Fix login")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^Archived/ }));
    await user.type(screen.getByRole("searchbox"), "login");
    await user.click(screen.getByRole("button", { name: "More for Fix login" }));
    await user.click(screen.getByRole("menuitem", { name: /^Restore/ }));
    expect(props.onArchive).toHaveBeenCalledWith("s3", false);
  });

  it("does not act on a session whose turn runs", () => {
    renderSidebar({ workingSessionIds: ["s1"], onDelete: vi.fn() });
    expect(screen.getByRole("button", { name: "More for Add a health endpoint" })).toBeDisabled();
  });

  it("lists sessions with status, turns and the fork origin", () => {
    renderSidebar();
    const list = screen.getByRole("list", { name: "Sessions in this folder" });
    const items = within(list).getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(within(items[0]).getByText("Verified")).toBeInTheDocument();
    expect(within(items[0]).getByText(/3 turns/)).toBeInTheDocument();
    expect(within(items[1]).getByText("Failed")).toBeInTheDocument();
    expect(within(items[1]).getByLabelText("Forked from Add a health endpoint")).toBeInTheDocument();
    expect(within(items[2]).getByText("New")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Add a health endpoint Verified/ })).toHaveAttribute(
      "aria-current",
      "true",
    );
  });

  it("shows live state before the last outcome", () => {
    renderSidebar({ workingSessionIds: ["s1"], waitingSessionIds: ["s2"] });
    expect(screen.getByText("Working")).toBeInTheDocument();
    expect(screen.getByText("Needs you")).toBeInTheDocument();
  });

  it("filters by title and says when nothing matches", async () => {
    const user = userEvent.setup();
    renderSidebar();
    await user.type(screen.getByLabelText("Search sessions"), "login");
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
    await user.clear(screen.getByLabelText("Search sessions"));
    await user.type(screen.getByLabelText("Search sessions"), "zzz");
    expect(screen.getByText("No session matches “zzz”.")).toBeInTheDocument();
  });

  it("selects another session but not while a turn runs", async () => {
    const user = userEvent.setup();
    const props = renderSidebar();
    await user.click(screen.getByRole("button", { name: /^Fix login/ }));
    expect(props.onSelect).toHaveBeenCalledWith("s3");
  });

  it("disables switching while a turn runs", () => {
    renderSidebar({ switchDisabled: true });
    expect(screen.getByRole("button", { name: /^Fix login/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: "New session" })).toBeDisabled();
  });

  it("renames with F2 and Enter, and Escape cancels", async () => {
    const user = userEvent.setup();
    const props = renderSidebar();
    screen.getByRole("button", { name: /^Fix login/ }).focus();
    await user.keyboard("{F2}");
    const input = screen.getByLabelText("Rename Fix login");
    await user.clear(input);
    await user.type(input, "Fix the login form{Enter}");
    expect(props.onRename).toHaveBeenCalledWith("s3", "Fix the login form");

    await user.click(screen.getByRole("button", { name: "Rename Add a health endpoint" }));
    await user.keyboard("{Escape}");
    expect(props.onRename).toHaveBeenCalledTimes(1);
  });

  it("has an empty state and a disconnected state", () => {
    const { unmount } = render(
      <SessionSidebar
        sessions={[]}
        activeSessionId={null}
        workingSessionIds={[]}
        waitingSessionIds={[]}
        connected
        onSelect={vi.fn()}
        onNew={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "Start a session" })).toBeInTheDocument();
    unmount();
    renderSidebar({ connected: false });
    expect(screen.getByText("Connect to Agent Forge to see your sessions.")).toBeInTheDocument();
  });

  it("offers notifications when the browser has them", async () => {
    const user = userEvent.setup();
    const onToggle = vi.fn();
    renderSidebar({ notifications: { supported: true, enabled: false, blocked: false, onToggle } });
    await user.click(screen.getByRole("button", { name: "Turn notifications on" }));
    expect(onToggle).toHaveBeenCalled();
  });
});

describe("session helpers", () => {
  it("formats last activity", () => {
    expect(relativeTime("2026-12-07T11:59:40Z", NOW)).toBe("just now");
    expect(relativeTime("2026-12-07T11:55:00Z", NOW)).toBe("5 min ago");
    expect(relativeTime("2026-12-07T09:00:00Z", NOW)).toBe("3 h ago");
    expect(relativeTime("2026-12-05T12:00:00Z", NOW)).toBe("2 d ago");
    expect(relativeTime(null, NOW)).toBe("");
  });

  it("puts approvals before work before the outcome", () => {
    expect(sessionStatus(sessions[0], true, true)).toBe("waiting");
    expect(sessionStatus(sessions[0], true, false)).toBe("working");
    expect(sessionStatus(sessions[0], false, false)).toBe("verified");
    expect(sessionStatus(sessions[2], false, false)).toBe("new");
  });

  it("badges the tab title and writes notification text", () => {
    expect(badgedTitle("Agent Forge Studio", 2)).toBe("(2) Agent Forge Studio");
    expect(badgedTitle("(2) Agent Forge Studio", 3)).toBe("(3) Agent Forge Studio");
    expect(badgedTitle("(3) Agent Forge Studio", 0)).toBe("Agent Forge Studio");
    expect(alertText({ kind: "waiting", title: "Fix login" }).title).toBe("Agent Forge needs you");
    expect(alertText({ kind: "failed", title: "Fix login" }).body).toContain("Fix login");
  });
});
