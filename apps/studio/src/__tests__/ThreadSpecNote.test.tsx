import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { specVerdict, ThreadSpecNote } from "../components/ThreadSpecNote";
import type { SuperThread, ThreadSpec } from "../types/workspace";

function spec(overrides: Partial<ThreadSpec> = {}): ThreadSpec {
  return {
    title: "Fix the total",
    digest: "6861f0e87c85aa11bb22cc33dd44ee55ff6677889900aabbccddeeff00112233",
    checked: true,
    passed: ["A1"],
    failed: [],
    pending: [],
    edited: [],
    by_hand: [],
    ...overrides,
  };
}

function note(value: ThreadSpec | null | undefined) {
  render(<ThreadSpecNote thread={{ spec: value } as SuperThread} />);
  return screen.queryByRole("note", { name: "Approved spec" });
}

describe("ThreadSpecNote", () => {
  it("shows nothing for a thread without a spec", () => {
    expect(note(null)).toBeNull();
  });

  it("names the spec and its digest before the checks ran", () => {
    const shown = note(spec({ checked: false, passed: [] }));
    expect(shown).toHaveTextContent("Held to the spec you approved: Fix the total 6861f0e87c85");
    expect(shown).not.toHaveTextContent("checks passed");
  });

  it("says how the checks did, and which failed", () => {
    expect(specVerdict(spec({ passed: ["A1"], failed: ["A2", "A3"] }))).toBe("1 of 3 checks passed, failed: A2, A3");
    expect(note(spec())).toHaveTextContent("1 of 1 checks passed.");
  });

  it("names the frozen files the worker edited, and says the edits were ignored", () => {
    const shown = note(spec({ edited: ["tests/a.sh"] }));
    expect(shown).toHaveTextContent("The worker edited a frozen check file. Your approved version was used");
    expect(shown).toHaveTextContent("tests/a.sh");
  });

  it("lists the checks left to the person", () => {
    const shown = note(spec({ by_hand: [{ id: "A4", requirement: "The page reads well" }] })) as HTMLElement;
    expect(within(shown).getByText("1 check is left to you")).toBeInTheDocument();
    expect(shown).toHaveTextContent("A4 The page reads well");
  });
});
