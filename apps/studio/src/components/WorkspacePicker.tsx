import { ArrowUp, Folder, FolderOpen, FolderPlus, MessageSquare } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { DialogHeader } from "./DialogHeader";
import type { FolderListing } from "../types/workspace";

interface WorkspacePickerProps {
  open: boolean;
  /** Folder to start browsing from, such as the folder Studio was launched in. */
  initialPath: string;
  /** Path of the workspace open now, or "" when none is open. */
  currentRoot: string;
  busy: boolean;
  /** Title of the conversation to move into the folder; absent when the dialog opens a folder. */
  moving?: string;
  browse: (path: string) => Promise<FolderListing>;
  onOpenFolder: (path: string, create: boolean) => Promise<void>;
  /** Start a conversation that needs no folder. */
  onStartScratch?: () => Promise<void>;
  /** Close without changing folder, even while no folder is open. */
  onCancel: () => void;
}

/**
 * Lets the user open an existing host folder, or create a new one, as the Studio workspace.
 */
export function WorkspacePicker({
  open,
  initialPath,
  currentRoot,
  busy,
  moving,
  browse,
  onOpenFolder,
  onStartScratch,
  onCancel,
}: WorkspacePickerProps) {
  const [pathInput, setPathInput] = useState(initialPath);
  const [listing, setListing] = useState<FolderListing | null>(null);
  const [newFolderName, setNewFolderName] = useState("");
  const [error, setError] = useState("");

  const loadListing = useCallback(
    async (target: string) => {
      setError("");
      try {
        const result = await browse(target);
        setListing(result);
        setPathInput(result.path);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to list folder.");
      }
    },
    [browse],
  );

  useEffect(() => {
    if (open) {
      setPathInput(initialPath);
      setNewFolderName("");
      void loadListing(initialPath);
    }
  }, [initialPath, loadListing, open]);

  useEffect(() => {
    if (!open) {
      return undefined;
    }
    const onKey = (ev: KeyboardEvent): void => {
      if (ev.key === "Escape") {
        onCancel();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onCancel]);

  if (!open) {
    return null;
  }

  async function submit(path: string, create: boolean): Promise<void> {
    setError("");
    try {
      await onOpenFolder(path, create);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to open folder.");
    }
  }

  async function startScratch(): Promise<void> {
    setError("");
    try {
      await onStartScratch?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start a conversation.");
    }
  }

  function handleOpenSubmit(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const target = pathInput.trim();
    if (target) {
      void submit(target, false);
    }
  }

  function handleCreateSubmit(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const name = newFolderName.trim();
    const base = listing?.path ?? pathInput.trim();
    if (!name || !base) {
      return;
    }
    const separator = base.includes("\\") && !base.includes("/") ? "\\" : "/";
    const target = name.startsWith("/") || name.startsWith("~")
      ? name
      : `${base.replace(/[\\/]+$/, "")}${separator}${name}`;
    void submit(target, true);
  }

  const browsing = listing?.path ?? "";
  const browsingName = browsing.split(/[\\/]/).filter(Boolean).pop() ?? browsing;

  return (
    <div className="dialog-backdrop" role="presentation">
      <section
        className="dialog workspace-picker"
        role="dialog"
        aria-modal="true"
        aria-labelledby="workspace-picker-title"
      >
        <DialogHeader
          titleId="workspace-picker-title"
          title={moving ? "Move to a project" : "Open a folder"}
          icon={FolderOpen}
          onClose={onCancel}
          closeLabel="Close folder picker"
        />

        <form id="workspace-path-form" className="dialog-toolbar" onSubmit={handleOpenSubmit}>
          <button
            type="button"
            className="btn-secondary btn-with-icon"
            disabled={busy || !listing?.parent}
            onClick={() => void loadListing(listing?.parent ?? "")}
            title="Parent folder"
          >
            <ArrowUp size={14} aria-hidden="true" />
            Up
          </button>
          <label htmlFor="workspace-path-input" className="sr-only">
            Folder path
          </label>
          <input
            id="workspace-path-input"
            className="token-input workspace-picker-path"
            value={pathInput}
            onChange={(ev) => setPathInput(ev.target.value)}
            placeholder="/home/you/projects/app"
            autoComplete="off"
            spellCheck={false}
          />
          <button
            type="button"
            className="btn-secondary"
            disabled={busy || !pathInput.trim()}
            onClick={() => void loadListing(pathInput.trim())}
          >
            Browse
          </button>
        </form>

        <div className="dialog-body">
          <p className="dialog-hint">
            {moving ? (
              <>
                Pick the project where “{moving}” carries on. Its files are copied there and never replace one of
                yours.
              </>
            ) : currentRoot ? (
              <>
                Open now: <code>{currentRoot}</code>
              </>
            ) : (
              "Pick the project folder the agent should work in, or create a new one."
            )}
          </p>

          {error ? (
            <div className="dialog-error" role="alert">
              {error}
            </div>
          ) : null}

          <section className="dialog-section" aria-labelledby="workspace-picker-inside">
            <h3 id="workspace-picker-inside" className="dialog-section-title">
              {browsingName ? `Inside ${browsingName}` : "Folders"}
            </h3>
            <ul className="workspace-picker-list" aria-label="Folders">
              {listing?.entries.map((entry) => {
                const isCurrent = entry.path === currentRoot;
                return (
                  <li key={entry.path}>
                    <button
                      type="button"
                      className={isCurrent ? "workspace-picker-item is-current" : "workspace-picker-item"}
                      onClick={() => void loadListing(entry.path)}
                      onDoubleClick={() => void submit(entry.path, false)}
                    >
                      {isCurrent ? (
                        <FolderOpen size={16} aria-hidden="true" className="workspace-picker-icon" />
                      ) : (
                        <Folder size={16} aria-hidden="true" className="workspace-picker-icon" />
                      )}
                      <span className="workspace-picker-name">{entry.name}/</span>
                      {isCurrent ? <span className="workspace-picker-meta">Open now</span> : null}
                    </button>
                  </li>
                );
              })}
              {listing && listing.entries.length === 0 ? (
                <li className="workspace-picker-empty">No subfolders.</li>
              ) : null}
              {listing?.truncated ? (
                <li className="workspace-picker-empty">Showing the first folders only.</li>
              ) : null}
            </ul>
          </section>

          <form className="dialog-section workspace-picker-create" onSubmit={handleCreateSubmit}>
            <label htmlFor="workspace-new-folder" className="dialog-section-title">
              New folder
            </label>
            <div className="dialog-row">
              <input
                id="workspace-new-folder"
                className="token-input workspace-picker-path"
                value={newFolderName}
                onChange={(ev) => setNewFolderName(ev.target.value)}
                placeholder="New folder name"
                aria-label="New folder name"
                autoComplete="off"
                spellCheck={false}
              />
              <button
                type="submit"
                className="btn-secondary btn-with-icon"
                disabled={busy || !newFolderName.trim()}
              >
                <FolderPlus size={14} aria-hidden="true" />
                {moving ? "Create and move" : "Create and open"}
              </button>
            </div>
          </form>
        </div>

        <footer className="dialog-footer">
          {onStartScratch ? (
            <button
              type="button"
              className="btn-secondary btn-with-icon"
              disabled={busy}
              title="Start a conversation that belongs to no project"
              onClick={() => void startScratch()}
            >
              <MessageSquare size={14} aria-hidden="true" />
              Start without a project
            </button>
          ) : (
            <span className="dialog-footer-meta" title={browsing}>
              {browsing}
            </span>
          )}
          <div className="dialog-footer-actions">
            <button type="button" className="btn-secondary" onClick={onCancel}>
              Cancel
            </button>
            <button
              type="submit"
              form="workspace-path-form"
              className="btn-primary"
              disabled={busy || !pathInput.trim()}
            >
              {moving ? (busy ? "Moving..." : "Move here") : busy ? "Opening..." : "Open"}
            </button>
          </div>
        </footer>
      </section>
    </div>
  );
}
