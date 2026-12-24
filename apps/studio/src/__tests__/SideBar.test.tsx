import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ConnectBar } from "../components/ConnectBar";

const props = {
  connected: true,
  connecting: false,
  git: null,
  onConnect: vi.fn(),
  waitingCount: 4,
  actions: [
    { id: "view.activityBar", title: "Show the side bar", category: "View", enabled: true, run: vi.fn() },
  ],
};

describe("side bar button", () => {
  it("carries what needs you only while the side bar is hidden", () => {
    const { rerender } = render(<ConnectBar {...props} sideBarHidden />);
    const button = screen.getByRole("button", { name: "Side bar" });
    expect(button).toHaveTextContent("4");
    expect(button).toHaveAttribute("title", expect.stringContaining("4 need you"));
    rerender(<ConnectBar {...props} />);
    expect(button).not.toHaveTextContent("4");
  });
});
