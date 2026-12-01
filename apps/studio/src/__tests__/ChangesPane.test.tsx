import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ChangesPane, groupByTurn, numberLines } from "../components/ChangesPane";
import type { ChangedFile, ChangeHunk } from "../types/acp";

const first: ChangeHunk = {
  id: "h1",
  oldStart: 2,
  oldLines: 1,
  newStart: 2,
  newLines: 1,
  lines: [
    { kind: " ", text: "line 1" },
    { kind: "-", text: "line 2" },
    { kind: "+", text: "line two" },
    { kind: " ", text: "line 3" },
  ],
};
const second: ChangeHunk = {
  id: "h2",
  oldStart: 18,
  oldLines: 0,
  newStart: 18,
  newLines: 1,
  lines: [
    { kind: " ", text: "line 17" },
    { kind: "+", text: "inserted" },
    { kind: " ", text: "line 18" },
  ],
};
const files: ChangedFile[] = [
  { path: "notes.md", status: "modified", binary: false, turn: 0, hunks: [{ ...first, id: "h3" }] },
  { path: "app.py", status: "modified", binary: false, turn: 2, hunks: [first, second] },
];
const turns = [
  { turn: 1, prompt: "start" },
  { turn: 2, prompt: "rename the helper" },
];

describe("ChangesPane", () => {
  it("numbers old and new lines across context, removals and additions", () => {
    expect(numberLines(first).map((l) => [l.oldNo, l.newNo])).toEqual([
      [1, 1],
      [2, null],
      [null, 2],
      [3, 3],
    ]);
    expect(numberLines(second).map((l) => [l.oldNo, l.newNo])).toEqual([
      [17, 17],
      [null, 18],
      [18, 19],
    ]);
  });

  it("groups files by turn, newest first, with files not from a turn last", () => {
    expect(groupByTurn(files, turns).map((g) => [g.turn, g.prompt, g.files.map((f) => f.path)])).toEqual([
      [2, "rename the helper", ["app.py"]],
      [0, "", ["notes.md"]],
    ]);
  });

  it("walks hunks with j and k, and accepts or rejects the selected one", async () => {
    const onReview = vi.fn();
    render(
      <ChangesPane
        files={files}
        turns={turns}
        loading={false}
        busy={false}
        focusPath="app.py"
        onReview={onReview}
        onOpenFile={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(screen.getByText("3 to review in 2 files")).toBeInTheDocument();
    screen.getByLabelText("Hunks to review").focus();
    await userEvent.keyboard("j");
    await userEvent.keyboard("r");
    expect(onReview).toHaveBeenLastCalledWith(["h2"], false);
    await userEvent.keyboard("ka");
    expect(onReview).toHaveBeenLastCalledWith(["h1"], true);
    await userEvent.click(screen.getAllByRole("button", { name: "Reject file" })[0]);
    expect(onReview).toHaveBeenLastCalledWith(["h1", "h2"], false);
  });
});
