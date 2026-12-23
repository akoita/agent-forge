import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AboutDialog } from "../components/AboutDialog";
import { HelpMenu } from "../components/HelpMenu";
import type { StudioAction } from "../utils/actions";

const action = (id: string): [string, StudioAction] => [id, { id, title: id, category: "Help", enabled: true, run: vi.fn() }];

afterEach(() => vi.unstubAllGlobals());

describe("HelpMenu", () => {
  it("holds the guide, shortcuts, news, problem report and About", async () => {
    const actions = new Map(["help.guide", "help.shortcuts", "help.news", "help.report", "help.about"].map(action));
    render(<HelpMenu actions={actions} expanded />);
    await userEvent.click(screen.getByRole("button", { name: "Help" }));
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([
      "Studio guide",
      "Keyboard shortcuts",
      "What's new",
      "Report a problem",
      "About Agent Forge Studio",
    ]);
    await userEvent.click(screen.getByRole("menuitem", { name: "About Agent Forge Studio" }));
    expect(actions.get("help.about")!.run).toHaveBeenCalledOnce();
    expect(screen.queryByRole("menu")).toBeNull();
  });
});

describe("AboutDialog", () => {
  it("shows the version that runs and copies it for a bug report", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ status: "ok", version: "0.23.0" })));
    const onClose = vi.fn();
    render(<AboutDialog onClose={onClose} />);
    expect(await screen.findByText("0.23.0")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Copy version details" }));
    expect(await navigator.clipboard.readText()).toMatch(/^Agent Forge: 0\.23\.0\nBrowser: /);
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalled();
  });

  it("says so when Studio does not answer", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new Error("offline"))));
    render(<AboutDialog onClose={() => undefined} />);
    await waitFor(() => expect(screen.getByText("No answer")).toBeVisible());
  });
});
