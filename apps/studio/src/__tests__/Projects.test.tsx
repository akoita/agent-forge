import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { StudioRoot } from "../App";
import { agentLine, projectSignal, proofLine } from "../components/ProjectTabs";
import type { ProjectActivity } from "../state/projects";
import type { ACPTransport } from "../types/acp";
import type { ProjectsResponse, WorkspaceTransport } from "../types/workspace";

function fakeAcp(): ACPTransport {
  return {
    connect: vi.fn(async () => {}),
    disconnect: vi.fn(),
    getConnectionState: () => "connected",
    initialize: vi.fn(async () => ({ protocolVersion: 1, agentCapabilities: {} })),
    listSessions: vi.fn(async () => ({ sessions: [] })),
    newSession: vi.fn(async () => ({ sessionId: "s1", configOptions: [] })),
    loadSession: vi.fn(async () => ({ configOptions: [] })),
    sendPrompt: vi.fn(async () => ({ stopReason: "end_turn" as const })),
    cancelSession: vi.fn(),
    setConfigOption: vi.fn(async () => ({ configOptions: [] })),
    setMode: vi.fn(async () => {}),
    respondToPermission: vi.fn(),
    onSessionUpdate: () => () => {},
    onPermissionRequest: () => () => {},
    onConnectionChange: () => () => {},
    setReadFileHandler: vi.fn(),
  };
}

const project = (root: string) => ({ root, name: root.split("/").pop() ?? root });

/** A bridge with several projects: each project client lists its own file. */
function fakeBridge(initial: ProjectsResponse) {
  let state = initial;
  const projectClient = (root: string): WorkspaceTransport => ({
    connectWithToken: vi.fn(async () => {}),
    resumeSession: vi.fn(async () => true),
    logout: vi.fn(async () => {}),
    getProject: () => root,
    getWorkspaceRoot: () => root,
    listTree: vi.fn(async () => [
      { path: `${project(root).name}.txt`, name: `${project(root).name}.txt`, kind: "file" as const, size: 1, mtime_ns: 1 },
    ]),
    readFile: vi.fn(async (path: string) => ({ path, content: "", size: 0, mtime_ns: 1, encoding: "utf-8" })),
    writeFile: vi.fn(async (path: string) => ({ path, size: 0, mtime_ns: 1 })),
    getGitStatus: vi.fn(async () => ({ branch: "main", entries: [] })),
    getGitDiff: vi.fn(async () => ({ diff: "", truncated: false })),
  });
  const base: WorkspaceTransport = {
    connectWithToken: vi.fn(async () => {}),
    resumeSession: vi.fn(async () => true),
    logout: vi.fn(async () => {}),
    getWorkspaceRoot: () => state.defaultProject ?? "",
    listTree: vi.fn(async () => []),
    readFile: vi.fn(),
    writeFile: vi.fn(),
    getGitStatus: vi.fn(async () => ({ branch: "main", entries: [] })),
    getGitDiff: vi.fn(async () => ({ diff: "", truncated: false })),
    browseFolders: vi.fn(async () => ({ path: "/work", parent: "/", entries: [], truncated: false })),
    openWorkspace: vi.fn(async (path: string) => {
      const others = state.projects.filter((p) => p.root !== path);
      state = {
        projects: [...others, project(path)],
        defaultProject: path,
        recent: state.recent.filter((p) => p.root !== path),
      };
      return path;
    }),
    listProjects: vi.fn(async () => state),
    closeProject: vi.fn(async (root: string) => {
      const projects = state.projects.filter((p) => p.root !== root);
      state = {
        projects,
        defaultProject: projects.at(-1)?.root ?? null,
        recent: [project(root), ...state.recent],
      };
      return state;
    }),
    forProject: vi.fn((root: string) => projectClient(root)),
  };
  return base;
}

describe("multi-project Studio", () => {
  it("keeps every open project mounted and switches the agents' context by tab", async () => {
    const user = userEvent.setup();
    const bridge = fakeBridge({
      projects: [project("/work/alpha"), project("/work/beta")],
      defaultProject: "/work/beta",
      recent: [project("/work/gamma")],
    });
    render(<StudioRoot transport={bridge} acpTransport={fakeAcp()} />);

    const tabs = await screen.findByRole("tablist", { name: "Open projects" });
    const alphaTab = within(tabs).getByRole("tab", { name: /alpha/ });
    const betaTab = within(tabs).getByRole("tab", { name: /beta/ });
    expect(betaTab).toHaveAttribute("aria-selected", "true");
    // Both projects load in their own view; only the selected one is shown.
    await waitFor(() => expect(bridge.forProject).toHaveBeenCalledWith("/work/alpha"));
    expect(await screen.findByText("beta.txt")).toBeVisible();
    await waitFor(() => expect(screen.getByText("alpha.txt")).not.toBeVisible());

    await user.click(alphaTab);
    expect(alphaTab).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("alpha.txt")).toBeVisible();
    expect(screen.getByText("beta.txt")).not.toBeVisible();
  });

  it("opens a recent project and closes one from the Projects board", async () => {
    const user = userEvent.setup();
    const bridge = fakeBridge({
      projects: [project("/work/alpha"), project("/work/beta")],
      defaultProject: "/work/alpha",
      recent: [project("/work/gamma")],
    });
    render(<StudioRoot transport={bridge} acpTransport={fakeAcp()} />);
    await screen.findByRole("tablist", { name: "Open projects" });
    const visibleBar = () => screen.getAllByRole("button", { name: "Projects" }).find((b) => b.checkVisibility?.() ?? true)!;

    await user.click(visibleBar());
    const board = screen.getByRole("dialog", { name: "Projects" });
    expect(within(board).getByText("On screen")).toBeInTheDocument();
    await user.click(within(board).getByRole("button", { name: /gamma/ }));
    expect(bridge.openWorkspace).toHaveBeenCalledWith("/work/gamma", false);
    await waitFor(() =>
      expect(screen.getAllByRole("tab", { name: /gamma/, selected: true }).length).toBeGreaterThan(0),
    );

    await user.click(visibleBar());
    const reopened = screen.getAllByRole("dialog", { name: "Projects" }).at(-1)!;
    await user.click(within(reopened).getByRole("button", { name: "Close beta" }));
    expect(bridge.closeProject).toHaveBeenCalledWith("/work/beta");
    await waitFor(() => expect(screen.queryAllByRole("tab", { name: /beta/ })).toHaveLength(0));
  });
});

describe("project signals", () => {
  const idle: ProjectActivity = { running: 0, waiting: 0, session: "", proof: null, toReview: 0 };

  it("puts the user's turn first, then work under way, then the last check", () => {
    expect(projectSignal(undefined)).toBe("idle");
    expect(projectSignal({ ...idle, running: 1, waiting: 1 })).toBe("waiting");
    expect(projectSignal({ ...idle, running: 2 })).toBe("running");
    expect(projectSignal({ ...idle, proof: { status: "failed", command: "pytest" } })).toBe("failed");
    expect(projectSignal({ ...idle, proof: { status: "passed", command: "pytest" } })).toBe("passed");
  });

  it("describes the agents and their proof in plain words", () => {
    expect(agentLine({ ...idle, waiting: 1 })).toBe("Waiting for your approval");
    expect(agentLine({ ...idle, running: 2 })).toBe("2 agents working");
    expect(proofLine(idle)).toBe("No check run yet");
    expect(proofLine({ ...idle, proof: { status: "passed", command: "npm test" }, toReview: 3 })).toBe(
      "npm test passed · 3 files to review",
    );
    expect(proofLine({ ...idle, proof: { status: "failed", command: "cd /workspace && pytest -q" } })).toBe(
      "pytest -q failed",
    );
  });
});
