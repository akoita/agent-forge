import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { TreeEntry } from "../types/workspace";
import { FileExplorer, containsPath } from "./FileExplorer";

const entries: TreeEntry[] = [
  { path: "src", name: "src", kind: "directory", size: 0, mtime_ns: 1 },
  { path: "src/app", name: "app", kind: "directory", size: 0, mtime_ns: 1 },
  { path: "src/app/main.py", name: "main.py", kind: "file", size: 1, mtime_ns: 1 },
  { path: "target", name: "target", kind: "directory", size: 0, mtime_ns: 1 },
  { path: "target/out.class", name: "out.class", kind: "file", size: 1, mtime_ns: 1 },
  { path: "README.md", name: "README.md", kind: "file", size: 1, mtime_ns: 1 },
];

function renderExplorer(activePath: string | null) {
  return render(
    <FileExplorer
      entries={entries}
      activePath={activePath}
      dirtyPaths={new Set()}
      gitStatusMap={new Map()}
      onSelectFile={vi.fn()}
    />,
  );
}

describe("FileExplorer", () => {
  it("starts with every folder closed", () => {
    renderExplorer(null);
    const explorer = screen.getByRole("complementary", { name: "Workspace Explorer" });
    expect(within(explorer).getByRole("button", { name: "src" })).toHaveAttribute("aria-expanded", "false");
    expect(within(explorer).getByRole("button", { name: "target" })).toHaveAttribute("aria-expanded", "false");
    expect(within(explorer).queryByText("out.class")).not.toBeInTheDocument();
    expect(within(explorer).getByText("README.md")).toBeInTheDocument();
  });

  it("opens the folders of the open file, and a click still closes them", async () => {
    const user = userEvent.setup();
    renderExplorer("src/app/main.py");
    expect(screen.getByText("main.py")).toBeInTheDocument();
    expect(screen.queryByText("out.class")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "src" }));
    expect(screen.queryByText("main.py")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "target" }));
    expect(screen.getByText("out.class")).toBeInTheDocument();
  });

  it("matches only whole path segments", () => {
    expect(containsPath("src", "src/a.py")).toBe(true);
    expect(containsPath("src", "srcx/a.py")).toBe(false);
    expect(containsPath("src", null)).toBe(false);
  });
});
