import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ExtensionsPanel } from "../components/ExtensionsPanel";
import { INITIAL_VIEWS, viewsReducer } from "../state/views";
import type { ExtensionsResponse } from "../types/workspace";

const DATA: ExtensionsResponse = {
  skills: [
    {
      name: "release-notes",
      description: "Write release notes from the git log.",
      scope: "project",
      plugin: "",
      location: ".agents/skills/release-notes/SKILL.md",
      modelInvocable: true,
      license: "",
      compatibility: "",
    },
    {
      name: "deploy",
      description: "Deploy the app.",
      scope: "plugin",
      plugin: "devtools",
      location: "~/.agent-forge/plugins/devtools/skills/deploy/SKILL.md",
      modelInvocable: false,
      license: "MIT",
      compatibility: "",
    },
  ],
  plugins: [
    {
      name: "devtools",
      version: "1.2.0",
      description: "Deploy helpers",
      scope: "user",
      format: "agent-plugins",
      enabled: true,
      location: "~/.agent-forge/plugins/devtools",
      skills: ["deploy"],
      mcpServers: ["devtools-api"],
      hooks: 1,
      notes: ["mcp.json: server 'old': the legacy 'sse' transport is not supported"],
    },
  ],
  hooks: [
    {
      event: "pre_tool",
      standardEvent: "PreToolUse",
      matcher: "Bash",
      command: "~/hooks/no_rm.sh",
      name: "",
      source: "~/.agent-forge/hooks.json",
    },
  ],
  blocked: [
    { kind: "plugin", path: ".agent-forge/plugins/theirs", allow: "plugins.allow_project = true" },
    { kind: "hooks", path: ".agent-forge/hooks.json", allow: "hooks.allow_project = true" },
  ],
  warnings: [],
};

function renderPanel(load = vi.fn().mockResolvedValue(DATA)) {
  const onUseSkill = vi.fn();
  const onOpenFile = vi.fn();
  const onClose = vi.fn();
  render(
    <ExtensionsPanel open connected load={load} onUseSkill={onUseSkill} onOpenFile={onOpenFile} onClose={onClose} />,
  );
  return { load, onUseSkill, onOpenFile, onClose };
}

describe("ExtensionsPanel", () => {
  it("lists skills with where they come from and puts one in the prompt box", async () => {
    const user = userEvent.setup();
    const { load, onUseSkill, onOpenFile } = renderPanel();

    expect(await screen.findByText("/release-notes")).toBeInTheDocument();
    expect(load).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("tab", { name: /Skills\s*2/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("Project")).toBeInTheDocument();
    expect(screen.getByText("devtools")).toBeInTheDocument();
    expect(screen.getByText("Only when you call it")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Use skill deploy" }));
    expect(onUseSkill).toHaveBeenCalledWith("deploy");
    // Only a project skill has a file the editor can open.
    await user.click(screen.getByRole("button", { name: "Open" }));
    expect(onOpenFile).toHaveBeenCalledWith(".agents/skills/release-notes/SKILL.md");
  });

  it("shows plugins with what they add, and project plugins that were not loaded", async () => {
    const user = userEvent.setup();
    renderPanel();
    await screen.findByText("/release-notes");

    await user.click(screen.getByRole("tab", { name: /Plugins/ }));
    expect(screen.getByText("1 skill · 1 MCP server · 1 hook")).toBeInTheDocument();
    expect(screen.getByText("1 item skipped")).toBeInTheDocument();
    const note = screen.getByRole("note");
    expect(within(note).getByText(".agent-forge/plugins/theirs")).toBeInTheDocument();
    expect(within(note).getByText("plugins.allow_project = true")).toBeInTheDocument();
    expect(within(note).queryByText(".agent-forge/hooks.json")).not.toBeInTheDocument();
  });

  it("shows active hooks by their standard event, and the blocked project hook file", async () => {
    const user = userEvent.setup();
    renderPanel();
    await screen.findByText("/release-notes");

    await user.click(screen.getByRole("tab", { name: /Hooks/ }));
    expect(screen.getByText("PreToolUse")).toBeInTheDocument();
    expect(screen.getByText("Bash")).toBeInTheDocument();
    expect(screen.getByText("From ~/.agent-forge/hooks.json")).toBeInTheDocument();
    expect(within(screen.getByRole("note")).getByText("hooks.allow_project = true")).toBeInTheDocument();
  });

  it("explains how to add the first skill, reloads on demand and reports a failure", async () => {
    const user = userEvent.setup();
    const load = vi
      .fn()
      .mockResolvedValueOnce({ skills: [], plugins: [], hooks: [], blocked: [], warnings: [] })
      .mockRejectedValueOnce(new Error("Bridge is offline."));
    renderPanel(load);

    expect(await screen.findByText(/No skills yet/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Reload extensions" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Bridge is offline.");
  });

  it("renders nothing while closed and does not read", () => {
    const load = vi.fn();
    const { container } = render(
      <ExtensionsPanel open={false} connected load={load} onUseSkill={vi.fn()} onOpenFile={vi.fn()} onClose={vi.fn()} />,
    );
    expect(container).toBeEmptyDOMElement();
    expect(load).not.toHaveBeenCalled();
  });
});

describe("side panel slot", () => {
  it("opening Extensions closes Sessions and Repo memory, and the other way round", () => {
    let state = viewsReducer(INITIAL_VIEWS, { type: "toggle", view: "memory" });
    state = viewsReducer(state, { type: "toggle", view: "extensions" });
    expect([state.memory, state.sessions, state.extensions]).toEqual([false, false, true]);
    state = viewsReducer(state, { type: "set", patch: { sessions: true, agent: true } });
    expect([state.memory, state.sessions, state.extensions]).toEqual([false, true, false]);
  });
});
