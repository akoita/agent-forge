import { FileText, RefreshCw, Search, Trash2, X } from "lucide-react";
import { useMemo, useState, type FormEvent } from "react";
import type { MemoryEntry, NoteSuggestion } from "../types/workspace";
import { visibleText } from "../utils/visibleText";
import { NoteAnswer } from "./NoteCard";

interface MemoryPanelProps {
  open: boolean;
  connected: boolean;
  memoryPath: string;
  entries: MemoryEntry[];
  /** Notes agents suggested that wait for an answer. */
  suggestions?: NoteSuggestion[];
  loading: boolean;
  onAdd: (text: string, category: string) => Promise<void> | void;
  onRemove: (entryId: string) => Promise<void> | void;
  onClear: () => Promise<void> | void;
  onAnswer?: (suggestionId: string, keep: boolean) => Promise<void> | void;
  onRefresh: () => Promise<void> | void;
  onOpenRawFile: (path: string) => void;
  onClose: () => void;
}

const CATEGORIES = ["general", "architecture", "testing", "conventions", "security"];
const DEFAULT_PATH = ".agent-forge/memory.md";

export function MemoryPanel({
  open,
  connected,
  memoryPath,
  entries,
  suggestions = [],
  loading,
  onAdd,
  onRemove,
  onClear,
  onAnswer,
  onRefresh,
  onOpenRawFile,
  onClose,
}: MemoryPanelProps) {
  const [query, setQuery] = useState("");
  const [textInput, setTextInput] = useState("");
  const [categoryInput, setCategoryInput] = useState("general");
  const [confirmClear, setConfirmClear] = useState(false);

  const filtered = useMemo(() => {
    const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (terms.length === 0) {
      return entries;
    }
    return entries.filter((entry) => {
      const hay = `${entry.id} ${entry.category} ${entry.text}`.toLowerCase();
      return terms.every((term) => hay.includes(term));
    });
  }, [entries, query]);

  if (!open) {
    return null;
  }

  async function handleSubmit(ev: FormEvent<HTMLFormElement>): Promise<void> {
    ev.preventDefault();
    const cleaned = textInput.trim();
    if (!cleaned || loading) {
      return;
    }
    setTextInput("");
    await onAdd(cleaned, categoryInput);
  }

  const canEdit = connected && !loading;

  return (
    <aside className="studio-sidebar studio-memory-slot" aria-label="Repository Memory Panel">
      <div className="panel-header session-sidebar-head">
        <span>Memory</span>
        <span className="session-sidebar-tools">
          <button
            type="button"
            className="btn-ghost session-icon-btn"
            aria-label="Reload memory"
            title="Reload the memory file"
            disabled={!canEdit}
            onClick={() => void onRefresh()}
          >
            <RefreshCw size={14} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="btn-ghost session-icon-btn"
            aria-label="Open memory file"
            title={`Open ${memoryPath || DEFAULT_PATH} in the editor`}
            disabled={!connected}
            onClick={() => onOpenRawFile(memoryPath || DEFAULT_PATH)}
          >
            <FileText size={14} aria-hidden="true" />
          </button>
          {entries.length > 0 && !confirmClear ? (
            <button
              type="button"
              className="btn-ghost session-icon-btn"
              aria-label="Clear all learnings"
              title="Remove every learning"
              disabled={!canEdit}
              onClick={() => setConfirmClear(true)}
            >
              <Trash2 size={14} aria-hidden="true" />
            </button>
          ) : null}
          <button
            type="button"
            className="btn-ghost session-icon-btn"
            aria-label="Close repo memory"
            title="Close repo memory"
            onClick={onClose}
          >
            <X size={14} aria-hidden="true" />
          </button>
        </span>
      </div>

      {confirmClear && entries.length > 0 ? (
        <div className="memory-confirm" role="alert">
          <span>
            Remove all {entries.length} learning{entries.length === 1 ? "" : "s"}? The agent stops seeing them.
          </span>
          <span className="memory-confirm-actions">
            <button type="button" className="btn-secondary" onClick={() => setConfirmClear(false)}>
              Cancel
            </button>
            <button
              type="button"
              className="btn-danger"
              disabled={loading}
              onClick={() => {
                setConfirmClear(false);
                void onClear();
              }}
            >
              Remove all
            </button>
          </span>
        </div>
      ) : null}

      {entries.length > 0 ? (
        <p className="memory-intro">Every agent in this project follows these notes, in new chats and open ones.</p>
      ) : null}

      <form className="memory-add-form" onSubmit={(ev) => void handleSubmit(ev)}>
        <label htmlFor="memory-text-input" className="sr-only">
          Memory learning note
        </label>
        <textarea
          id="memory-text-input"
          className="token-input memory-text-input"
          placeholder="Add a note, e.g. Run pytest -q before committing"
          rows={2}
          value={textInput}
          disabled={!canEdit}
          onChange={(ev) => setTextInput(ev.target.value)}
          onKeyDown={(ev) => {
            if (ev.key === "Enter" && !ev.shiftKey) {
              ev.preventDefault();
              ev.currentTarget.form?.requestSubmit();
            }
          }}
        />
        <div className="memory-add-row">
          <label htmlFor="memory-category-select" className="sr-only">
            Memory category
          </label>
          <select
            id="memory-category-select"
            className="agent-select memory-category-select"
            value={categoryInput}
            disabled={!canEdit}
            onChange={(ev) => setCategoryInput(ev.target.value)}
          >
            {CATEGORIES.map((cat) => (
              <option key={cat} value={cat}>
                {cat}
              </option>
            ))}
          </select>
          <button type="submit" className="btn-primary" disabled={!canEdit || !textInput.trim()}>
            Add
          </button>
        </div>
      </form>

      {suggestions.length > 0 ? (
        <section className="note-suggestions" aria-label="Suggested notes">
          <h3 className="memory-category">Suggested by the agent</h3>
          {suggestions.map((note) => (
            <div key={note.id} className="note-card">
              <NoteAnswer note={note} busy={!canEdit} onAnswer={(keep) => void onAnswer?.(note.id, keep)} />
            </div>
          ))}
        </section>
      ) : null}

      {entries.length > 0 ? (
        <div className="session-search">
          <Search size={14} aria-hidden="true" className="session-search-icon" />
          <input
            id="memory-search-input"
            type="search"
            className="token-input session-search-input"
            placeholder="Filter learnings"
            aria-label="Filter repository memory"
            value={query}
            onChange={(ev) => setQuery(ev.target.value)}
          />
        </div>
      ) : null}

      <ul className="memory-list">
        {entries.length === 0 ? (
          <li className="empty-hint">
            No notes yet. Add one above, or tell the agent in the chat to remember something. Every agent in this
            project follows the notes. They are saved in {memoryPath || DEFAULT_PATH}.
          </li>
        ) : filtered.length === 0 ? (
          <li className="empty-hint">No learning matches “{query.trim()}”.</li>
        ) : (
          filtered.map((entry) => (
            <li key={entry.id} className="memory-card">
              <div className="memory-card-top">
                <span className="memory-category">{entry.category}</span>
                <button
                  type="button"
                  className="btn-ghost session-icon-btn memory-remove-btn"
                  disabled={loading}
                  aria-label={`Remove ${entry.id}`}
                  title="Remove this learning"
                  onClick={() => void onRemove(entry.id)}
                >
                  <X size={14} aria-hidden="true" />
                </button>
              </div>
              <div className="memory-card-text">{visibleText(entry.text)}</div>
            </li>
          ))
        )}
      </ul>
    </aside>
  );
}
