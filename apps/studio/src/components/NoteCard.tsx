import { BookMarked, Check } from "lucide-react";
import { useEffect, useState } from "react";
import type { ToolCallEntry } from "./ToolCallCard";
import type { MemoryEntry, NoteSuggestion } from "../types/workspace";
import { visibleText } from "../utils/visibleText";

/** What the cards of suggested notes need from the project's memory. */
export interface NoteMemory {
  entries: MemoryEntry[];
  suggestions: NoteSuggestion[];
  /** Ids of kept suggestions, each with the id of its note. */
  kept: Record<string, string>;
  loading: boolean;
  load: () => Promise<void>;
  answer: (suggestionId: string, keep: boolean) => Promise<void>;
}

/** The id of the suggestion a finished `suggest_note` call suggested, or "". */
export function noteIdOf(entry: ToolCallEntry): string {
  if (entry.title !== "suggest_note") return "";
  for (const block of entry.content) {
    if (block.type !== "content" || block.content.type !== "text") continue;
    const match = /Suggested note (sug-[0-9a-f]{16})/.exec(block.content.text);
    if (match) return match[1];
  }
  return "";
}

/** The text of a suggested note, what it replaces, a warning, and the two answers. */
export function NoteAnswer({
  note,
  busy,
  onAnswer,
}: {
  note: NoteSuggestion;
  busy: boolean;
  onAnswer: (keep: boolean) => void;
}) {
  return (
    <>
      <div className="memory-card-text">{visibleText(note.text)}</div>
      {note.replaces_text ? (
        <div className="note-replaces">
          Replaces: <s>{visibleText(note.replaces_text)}</s>
        </div>
      ) : null}
      {note.outside_text ? (
        <p className="note-warning">
          The agent had read text from outside the project. Keep this only if it is what you want later chats to
          follow.
        </p>
      ) : null}
      <div className="note-actions">
        <button
          type="button"
          className="btn-primary"
          disabled={busy}
          title="Save this note. Every later chat in this project reads it."
          onClick={() => onAnswer(true)}
        >
          Keep
        </button>
        <button
          type="button"
          className="btn-secondary"
          disabled={busy}
          title="Drop this note. Agents cannot suggest it again."
          onClick={() => onAnswer(false)}
        >
          Dismiss
        </button>
      </div>
    </>
  );
}

/** A note the agent suggested, where it did in the chat. The agent never waits for the answer. */
export function NoteCard({ id, memory }: { id: string; memory: NoteMemory }) {
  const waiting = memory.suggestions.find((note) => note.id === id);
  const saved = memory.entries.find((entry) => entry.id === memory.kept[id]);
  const known = Boolean(waiting || saved);
  const [asked, setAsked] = useState(false);
  const { load } = memory;
  useEffect(() => {
    if (known || asked) return;
    void load().finally(() => setAsked(true));
  }, [asked, known, load]);

  if (waiting) {
    return (
      <section className="note-card" aria-label="Suggested note">
        <div className="note-card-head">
          <BookMarked size={14} aria-hidden="true" />
          <span>Remember this for the project?</span>
        </div>
        <NoteAnswer note={waiting} busy={memory.loading} onAnswer={(keep) => void memory.answer(id, keep)} />
      </section>
    );
  }
  if (saved) {
    return (
      <div className="note-line">
        <Check size={14} aria-hidden="true" />
        <span>Saved to memory: {visibleText(saved.text)}</span>
      </div>
    );
  }
  return asked ? (
    <div className="note-line">
      <BookMarked size={14} aria-hidden="true" />
      <span>Suggested a note that is not in memory.</span>
    </div>
  ) : null;
}
