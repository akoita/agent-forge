import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { PreviewPane } from "../components/PreviewPane";
import type { PreviewPort } from "../types/workspace";

const target = { sessionId: "s1", port: 3000, url: "http://127.0.0.1:41000/" };

function renderPane(ports: PreviewPort[] = [{ ...target }]) {
  const onSelectPort = vi.fn();
  const onClose = vi.fn();
  render(
    <PreviewPane target={target} ports={ports} onSelectPort={onSelectPort} onClose={onClose} />,
  );
  return { onSelectPort, onClose, frame: () => screen.getByTitle("Preview of port 3000") };
}

describe("PreviewPane", () => {
  it("frames the forwarded origin in a sandboxed iframe", () => {
    const { frame } = renderPane();
    expect(frame()).toHaveAttribute("src", "http://127.0.0.1:41000/");
    expect(frame().getAttribute("sandbox")).toContain("allow-scripts");
    expect(screen.getByRole("link", { name: "Open in a browser tab" })).toHaveAttribute(
      "rel",
      "noopener noreferrer",
    );
  });

  it("navigates to a typed path and reloads on Enter", async () => {
    const user = userEvent.setup();
    const { frame } = renderPane();
    const box = screen.getByLabelText("Preview path");
    await user.clear(box);
    await user.type(box, "api/pets?limit=2{Enter}");
    expect(box).toHaveValue("/api/pets?limit=2");
    expect(frame()).toHaveAttribute("src", "http://127.0.0.1:41000/api/pets?limit=2");

    const before = frame();
    await user.click(screen.getByRole("button", { name: "Reload preview" }));
    expect(frame()).not.toBe(before);
    expect(frame()).toHaveAttribute("src", "http://127.0.0.1:41000/api/pets?limit=2");

    await user.type(box, "/typo");
    await user.keyboard("{Escape}");
    expect(box).toHaveValue("/api/pets?limit=2");
  });

  it("emulates device widths", async () => {
    const user = userEvent.setup();
    const { frame } = renderPane();
    expect(frame().style.width).toBe("");
    await user.click(screen.getByRole("button", { name: "Phone" }));
    expect(frame().style.width).toBe("390px");
    expect(screen.getByRole("button", { name: "Phone" })).toHaveAttribute("aria-pressed", "true");
    await user.click(screen.getByRole("button", { name: "Fit" }));
    expect(frame().style.width).toBe("");
  });

  it("switches between servers and closes", async () => {
    const user = userEvent.setup();
    const other: PreviewPort = { sessionId: "s1", port: 8000, url: null };
    const { onSelectPort, onClose } = renderPane([{ ...target }, other]);
    await user.selectOptions(screen.getByLabelText("Server"), "s1:8000");
    expect(onSelectPort).toHaveBeenCalledWith(other);
    await user.click(screen.getByRole("button", { name: "Close preview" }));
    expect(onClose).toHaveBeenCalled();
  });
});
