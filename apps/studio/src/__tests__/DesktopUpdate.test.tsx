import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { StudioRoot } from "../App";
import { SLOW_INSTALL_MS } from "../components/InstallingUpdate";
import { SettingsMenu } from "../components/SettingsMenu";
import { UpdateButton } from "../components/UpdateButton";
import { desktopQuit, useUnsavedCheck, type UpdateState } from "../state/desktopUpdates";
import type { WorkspaceTransport } from "../types/workspace";

const NONE: UpdateState = {
  current: "0.22.0",
  version: null,
  notesUrl: null,
  phase: "none",
  progress: 0,
  waitsFor: null,
  lastCheck: null,
  checking: false,
  automatic: true,
};
const AVAILABLE: UpdateState = {
  ...NONE,
  version: "0.23.0",
  notesUrl: "https://github.com/akoita/agent-forge/releases/tag/v0.23.0",
  phase: "available",
  lastCheck: "ok",
};

function desktop(first: UpdateState | null) {
  let push: (state: UpdateState) => void = () => undefined;
  const updates = {
    state: vi.fn(async () => first),
    onState: vi.fn((listener: (state: UpdateState) => void) => {
      push = listener;
      return () => undefined;
    }),
    check: vi.fn(async () => null),
    update: vi.fn(async () => null),
    cancel: vi.fn(async () => null),
    setAutomatic: vi.fn(async () => null),
    setUnsaved: vi.fn(async (_unsaved: boolean) => null),
  };
  window.agentForgeDesktop = { updates };
  return { updates, push: (state: UpdateState) => act(() => push(state)) };
}

afterEach(() => {
  delete window.agentForgeDesktop;
});

describe("UpdateButton", () => {
  it("shows nothing in a browser or while the app is up to date", async () => {
    const { container, unmount } = render(<UpdateButton />);
    expect(container).toBeEmptyDOMElement();
    unmount();
    const { updates } = desktop(NONE);
    const second = render(<UpdateButton />);
    await waitFor(() => expect(updates.state).toHaveBeenCalled());
    expect(second.container).toBeEmptyDOMElement();
  });

  it("updates on one click, with the release notes beside it", async () => {
    const { updates } = desktop(AVAILABLE);
    render(<UpdateButton />);
    const button = await screen.findByRole("button", { name: "Update to 0.23.0" });
    expect(screen.getByRole("link", { name: "What's new in 0.23.0" })).toHaveAttribute("href", AVAILABLE.notesUrl);
    expect(updates.update).not.toHaveBeenCalled();
    await userEvent.click(button);
    expect(updates.update).toHaveBeenCalledOnce();
  });

  it("shows progress and why it waits, and can be cancelled until it installs", async () => {
    const { updates, push } = desktop(AVAILABLE);
    render(<UpdateButton />);
    await screen.findByRole("button", { name: "Update to 0.23.0" });
    push({ ...AVAILABLE, phase: "downloading", progress: 40 });
    expect(screen.getByRole("status")).toHaveTextContent("Downloading 40%");
    push({ ...AVAILABLE, phase: "waiting", waitsFor: "agents" });
    expect(screen.getByRole("status")).toHaveTextContent("Update waits for agents");
    await userEvent.click(screen.getByRole("button", { name: "Cancel update" }));
    expect(updates.cancel).toHaveBeenCalledOnce();
    push({ ...AVAILABLE, phase: "installing" });
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("tells the app about unsaved work while a restart is coming, and only then", async () => {
    const { updates, push } = desktop(AVAILABLE);
    let unsaved = true;
    const check = () => unsaved;
    function Project() {
      useUnsavedCheck(check);
      return <UpdateButton />;
    }
    render(<Project />);
    await screen.findByRole("button", { name: "Update to 0.23.0" });
    expect(updates.setUnsaved).not.toHaveBeenCalled();
    push({ ...AVAILABLE, phase: "downloading" });
    expect(updates.setUnsaved).toHaveBeenLastCalledWith(true);
    unsaved = false;
    await waitFor(() => expect(updates.setUnsaved).toHaveBeenLastCalledWith(false));
    push(AVAILABLE);
    const calls = updates.setUnsaved.mock.calls.length;
    await new Promise((done) => setTimeout(done, 700));
    expect(updates.setUnsaved).toHaveBeenCalledTimes(calls);
  });
});

describe("updates in Settings", () => {
  it("turns daily checks off and checks on request", async () => {
    const { updates, push } = desktop(NONE);
    render(<SettingsMenu actions={new Map()} expanded />);
    await userEvent.click(screen.getByRole("button", { name: "Settings" }));
    expect(await screen.findByText("Version 0.22.0")).toBeVisible();
    await userEvent.click(screen.getByRole("menuitemcheckbox", { name: "Look for updates daily" }));
    expect(updates.setAutomatic).toHaveBeenCalledWith(false);
    await userEvent.click(screen.getByRole("menuitem", { name: /Check for updates/ }));
    expect(updates.check).toHaveBeenCalledOnce();
    push({ ...NONE, lastCheck: "failed" });
    expect(screen.getByRole("status")).toHaveTextContent("No answer");
    push({ ...NONE, lastCheck: "ok" });
    expect(screen.getByRole("status")).toHaveTextContent("Up to date");
  });

  it("has no update items in a browser", async () => {
    render(<SettingsMenu actions={new Map()} expanded />);
    await userEvent.click(screen.getByRole("button", { name: "Settings" }));
    expect(screen.queryByText(/Version/)).toBeNull();
  });
});

describe("quitting", () => {
  it("tells the app whether work would be lost, and is not offered in a browser", () => {
    expect(desktopQuit()).toBeUndefined();
    const { updates } = desktop(NONE);
    expect(desktopQuit()).toBeUndefined(); // An app from before Quit.
    const quit = vi.fn(async (_unsaved: boolean) => null);
    window.agentForgeDesktop = { updates, quit };
    let unsaved = true;
    const check = () => unsaved;
    function Project() {
      useUnsavedCheck(check);
      return null;
    }
    render(<Project />);
    desktopQuit()!();
    expect(quit).toHaveBeenLastCalledWith(true);
    unsaved = false;
    desktopQuit()!();
    expect(quit).toHaveBeenLastCalledWith(false);
  });
});

describe("while an update installs", () => {
  const INSTALLING: UpdateState = { ...AVAILABLE, phase: "installing" };
  const transport = () =>
    ({ resumeSession: vi.fn(async () => false), getWorkspaceRoot: () => "", listTree: vi.fn(async () => []) }) as unknown as WorkspaceTransport;

  afterEach(() => vi.useRealTimers());

  it("covers Studio with one calm message, and uncovers it when the install fails", async () => {
    const { push } = desktop(AVAILABLE);
    const { container } = render(<StudioRoot transport={transport()} />);
    await screen.findByRole("button", { name: "Update to 0.23.0" });
    push(INSTALLING);
    const dialog = screen.getByRole("dialog", { name: "Updating to 0.23.0" });
    expect(dialog).toHaveFocus();
    expect(dialog).toHaveTextContent(/opens again by itself/);
    expect(container.querySelector(".studio-projects")).toHaveAttribute("inert");
    push(AVAILABLE);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(container.querySelector(".studio-projects")).not.toHaveAttribute("inert");
  });

  it("gives Studio back when the install takes too long", async () => {
    const { push } = desktop(AVAILABLE);
    const { container } = render(<StudioRoot transport={transport()} />);
    await screen.findByRole("button", { name: "Update to 0.23.0" });
    vi.useFakeTimers();
    push(INSTALLING);
    expect(screen.queryByRole("button", { name: "Back to Studio" })).toBeNull();
    act(() => vi.advanceTimersByTime(SLOW_INSTALL_MS));
    expect(screen.getByRole("link", { name: "Open download page" })).toHaveAttribute("href", AVAILABLE.notesUrl);
    act(() => screen.getByRole("button", { name: "Back to Studio" }).click());
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(container.querySelector(".studio-projects")).not.toHaveAttribute("inert");
  });
});
