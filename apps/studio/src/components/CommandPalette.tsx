import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import {
  formatChord,
  searchPalette,
  type HistoryItem,
  type PaletteItem,
  type StudioAction,
} from "../utils/actions";

interface CommandPaletteProps {
  open: boolean;
  actions: StudioAction[];
  history: HistoryItem[];
  onClose: () => void;
  onPickHistory: (item: HistoryItem) => void;
}

const HISTORY_LABEL: Record<HistoryItem["kind"], string> = {
  prompt: "Prompt",
  file: "File",
  command: "Command",
  session: "Conversation",
};

function itemKey(item: PaletteItem): string {
  return item.type === "action" ? `a-${item.action.id}` : `h-${item.item.id}`;
}

/**
 * Ctrl+Shift+P: run any Studio action by name, or jump to a past prompt, a
 * file the agent touched, a command it ran or another conversation.
 */
export function CommandPalette({ open, actions, history, onClose, onPickHistory }: CommandPaletteProps) {
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState(0);
  const listRef = useRef<HTMLDivElement>(null);

  const results = useMemo(() => searchPalette(query, actions, history), [query, actions, history]);

  useEffect(() => setSelected(0), [query]);

  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>(`[data-index="${selected}"]`)?.scrollIntoView({ block: "nearest" });
  }, [selected]);

  if (!open) {
    return null;
  }

  // Start empty next time, whichever way the palette closes.
  const close = (): void => {
    setQuery("");
    setSelected(0);
    onClose();
  };

  const pick = (item: PaletteItem | undefined): void => {
    if (!item) return;
    close();
    if (item.type === "action") {
      item.action.run();
    } else {
      onPickHistory(item.item);
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>): void => {
    if (event.key === "Escape") {
      event.preventDefault();
      close();
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      setSelected((i) => (results.length ? (i + 1) % results.length : 0));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setSelected((i) => (results.length ? (i - 1 + results.length) % results.length : 0));
    } else if (event.key === "Enter") {
      event.preventDefault();
      pick(results[selected]);
    }
  };

  const firstHistory = results.findIndex((r) => r.type === "history");
  const activeId = results[selected] ? `palette-${itemKey(results[selected])}` : undefined;

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Command palette" onClick={close}>
      <div className="quick-open-card command-palette" onClick={(ev) => ev.stopPropagation()}>
        <input
          type="text"
          className="quick-open-input"
          autoFocus
          value={query}
          onChange={(ev) => setQuery(ev.target.value)}
          onKeyDown={onKeyDown}
          placeholder="Run an action, or search prompts, files and commands from this conversation"
          aria-label="Search actions and history"
          role="combobox"
          aria-expanded="true"
          aria-controls="command-palette-list"
          aria-activedescendant={activeId}
        />
        <div className="quick-open-results" role="listbox" id="command-palette-list" ref={listRef}>
          {results.length === 0 ? (
            <div className="empty-hint">No matching actions or history</div>
          ) : (
            results.map((result, idx) => (
              <div key={itemKey(result)}>
                {idx === firstHistory ? <div className="palette-section">From your conversations</div> : null}
                <div
                  id={`palette-${itemKey(result)}`}
                  role="option"
                  aria-selected={idx === selected}
                  data-index={idx}
                  className={`quick-open-item palette-item${idx === selected ? " is-selected" : ""}`}
                  onMouseMove={() => setSelected(idx)}
                  onClick={() => pick(result)}
                >
                  {result.type === "action" ? (
                    <>
                      <span className="palette-title">
                        <span className="palette-category">{result.action.category}:</span> {result.action.title}
                      </span>
                      {result.action.keys ? <kbd className="palette-keys">{formatChord(result.action.keys)}</kbd> : null}
                    </>
                  ) : (
                    <>
                      <span className="palette-title">
                        <span className="palette-category">{HISTORY_LABEL[result.item.kind]}:</span>{" "}
                        <span className="palette-history-label">{result.item.label}</span>
                      </span>
                      {result.item.detail ? <span className="quick-open-path">{result.item.detail}</span> : null}
                    </>
                  )}
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}

interface ShortcutsViewProps {
  open: boolean;
  actions: StudioAction[];
  onClose: () => void;
}

/** Every bound shortcut, grouped by category, from the same registry. */
export function ShortcutsView({ open, actions, onClose }: ShortcutsViewProps) {
  if (!open) return null;
  const bound = actions.filter((a) => a.keys);
  const categories = [...new Set(bound.map((a) => a.category))];
  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Keyboard shortcuts" onClick={onClose}>
      <div
        className="quick-open-card shortcuts-card"
        onClick={(ev) => ev.stopPropagation()}
        onKeyDown={(ev) => {
          if (ev.key === "Escape") onClose();
        }}
      >
        <div className="shortcuts-head">
          <h2>Keyboard shortcuts</h2>
          <button type="button" className="btn-secondary" onClick={onClose} autoFocus>
            Close
          </button>
        </div>
        {categories.map((category) => (
          <section key={category}>
            <h3>{category}</h3>
            <dl className="shortcuts-list">
              {bound
                .filter((a) => a.category === category)
                .map((a) => (
                  <div key={a.id} className="shortcuts-row">
                    <dt>{a.title}</dt>
                    <dd>
                      <kbd>{formatChord(a.keys!)}</kbd>
                    </dd>
                  </div>
                ))}
            </dl>
          </section>
        ))}
        <p className="shortcuts-foot">
          In the prompt box: <kbd>Enter</kbd> sends, <kbd>Shift+Enter</kbd> adds a line, <kbd>@</kbd> mentions a file,{" "}
          <kbd>/</kbd> runs a command, <kbd>Esc</kbd> stops a running turn.
        </p>
      </div>
    </div>
  );
}
