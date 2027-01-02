import { render, waitFor } from "@testing-library/react";
import { useRef } from "react";
import { describe, expect, it, vi } from "vitest";
import { useFollowBottom } from "../hooks/useFollowBottom";

function Box({ items, jumpKey }: { items: number; jumpKey: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const onScroll = useFollowBottom(ref, items, jumpKey);
  return <div data-testid="box" ref={ref} onScroll={onScroll} />;
}

/** jsdom has no layout: give the box a fixed size and a content height. */
function size(el: HTMLElement, scrollHeight: number) {
  Object.defineProperty(el, "clientHeight", { configurable: true, value: 100 });
  Object.defineProperty(el, "scrollHeight", { configurable: true, value: scrollHeight });
}

describe("useFollowBottom (#454)", () => {
  it("follows new content while the reader is at the bottom", () => {
    const { getByTestId, rerender } = render(<Box items={1} jumpKey="a" />);
    const box = getByTestId("box");
    size(box, 500);
    rerender(<Box items={2} jumpKey="a" />);
    expect(box.scrollTop).toBe(500);
  });

  it("leaves the position alone after the reader scrolls up, until the jump key changes", () => {
    const { getByTestId, rerender } = render(<Box items={1} jumpKey="a" />);
    const box = getByTestId("box");
    size(box, 500);
    box.scrollTop = 50;
    box.dispatchEvent(new Event("scroll"));
    size(box, 800);
    rerender(<Box items={2} jumpKey="a" />);
    expect(box.scrollTop).toBe(50);
    rerender(<Box items={3} jumpKey="b" />);
    expect(box.scrollTop).toBe(800);
  });

  it("follows a card that appears later without new timeline content", async () => {
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    const { getByTestId } = render(<Box items={1} jumpKey="a" />);
    const box = getByTestId("box");
    size(box, 700);
    box.append(document.createElement("div"));
    await waitFor(() => expect(box.scrollTop).toBe(700));
    vi.unstubAllGlobals();
  });
});
