import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { MemoryPanel } from "../components/MemoryPanel";
import { NoteCard, noteIdOf, type NoteMemory } from "../components/NoteCard";
import type { ToolCallEntry } from "../components/ToolCallCard";
import type { NoteSuggestion } from "../types/workspace";

const ID = "mem-0a1b2c3d";
const NOTE: NoteSuggestion = {
  id: ID,
  category: "testing",
  text: "Integration tests need the database running.",
  replaces: "",
  replaces_text: "",
  outside_text: false,
};

function memory(patch: Partial<NoteMemory> = {}): NoteMemory {
  return {
    entries: [],
    suggestions: [NOTE],
    loading: false,
    load: vi.fn(async () => {}),
    answer: vi.fn(async () => {}),
    ...patch,
  };
}

function call(title: string, text: string): ToolCallEntry {
  return {
    kind: "tool",
    id: "t1",
    title,
    status: "completed",
    content: [{ type: "content", content: { type: "text", text } }],
    locations: [],
  } as unknown as ToolCallEntry;
}

describe("NoteCard", () => {
  it("reads the note's id from the tool's answer only", () => {
    expect(noteIdOf(call("suggest_note", `Suggested note ${ID}. It is not saved yet`))).toBe(ID);
    expect(noteIdOf(call("suggest_note", "The note is empty."))).toBe("");
    expect(noteIdOf(call("read_file", `Suggested note ${ID}`))).toBe("");
  });

  it("keeps or dismisses a waiting note", async () => {
    const store = memory();
    render(<NoteCard id={ID} memory={store} />);
    expect(screen.getByText(NOTE.text)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Keep" }));
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(store.answer).toHaveBeenNthCalledWith(1, ID, true);
    expect(store.answer).toHaveBeenNthCalledWith(2, ID, false);
    expect(store.load).not.toHaveBeenCalled();
  });

  it("warns after outside text and shows the note it replaces", () => {
    const note = { ...NOTE, outside_text: true, replaces: "mem-1", replaces_text: "Old fact." };
    render(<NoteCard id={ID} memory={memory({ suggestions: [note] })} />);
    expect(screen.getByText(/text from outside the project/)).toBeInTheDocument();
    expect(screen.getByText("Old fact.")).toBeInTheDocument();
  });

  it("loads the memory once for a note it does not know, then says what became of it", async () => {
    const store = memory({ suggestions: [] });
    const { rerender } = render(<NoteCard id={ID} memory={store} />);
    await act(async () => {});
    expect(store.load).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/not in memory/)).toBeInTheDocument();
    const saved = { id: ID, category: "testing", text: NOTE.text, created_at: "" };
    rerender(<NoteCard id={ID} memory={{ ...store, entries: [saved] }} />);
    expect(screen.getByText(`Saved to memory: ${NOTE.text}`)).toBeInTheDocument();
  });
});

describe("MemoryPanel suggestions", () => {
  it("lists suggested notes above the saved ones", async () => {
    const onAnswer = vi.fn();
    const noop = () => {};
    render(
      <MemoryPanel
        open
        connected
        memoryPath=""
        entries={[]}
        suggestions={[NOTE]}
        loading={false}
        onAdd={noop}
        onRemove={noop}
        onClear={noop}
        onRefresh={noop}
        onAnswer={onAnswer}
        onOpenRawFile={noop}
        onClose={noop}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Keep" }));
    expect(onAnswer).toHaveBeenCalledWith(ID, true);
  });
});
