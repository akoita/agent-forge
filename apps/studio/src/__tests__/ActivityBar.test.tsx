import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ActivityBar } from "../components/ActivityBar";
import type { StudioAction } from "../utils/actions";

const action = (id: string, title: string): StudioAction =>
  ({ id, title, category: "View", enabled: true, run: vi.fn() }) as unknown as StudioAction;

describe("ActivityBar", () => {
  it("shows live work and a waiting count on the Super-Agent slot", () => {
    render(
      <ActivityBar
        actions={[action("view.superAgent", "Show or hide Super-Agent")]}
        pressed={{ "view.superAgent": false }}
        badges={{ "view.superAgent": 1 }}
        live={{ "view.superAgent": 2 }}
      />,
    );
    const button = screen.getByRole("button", { name: "Super-Agent" });
    expect(button).toHaveAttribute("title", "Show or hide Super-Agent · 2 working · 1 need you");
    expect(screen.getByTestId("live-view.superAgent")).toBeInTheDocument();
    expect(button).toHaveTextContent("1");
  });

  it("leaves out views that already have a control on screen", () => {
    render(
      <ActivityBar
        actions={[
          action("view.explorer", "Show or hide files"),
          action("palette.open", "Show all actions"),
          action("agent.verify", "Show verification"),
          action("view.processes", "Show running processes"),
        ]}
        pressed={{}}
      />,
    );
    expect(screen.getAllByRole("button").map((b) => b.getAttribute("aria-label"))).toEqual(["Files"]);
  });
});
