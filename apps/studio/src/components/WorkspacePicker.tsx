import { useCallback, useEffect, useState, type FormEvent } from "react";
import type { FolderListing } from "../types/workspace";

interface WorkspacePickerProps {
  open: boolean;
  /** Folder to start browsing from, such as the folder Studio was launched in. */
  initialPath: string;
  /** Path of the workspace open now, or "" when none is open. */
  currentRoot: string;
  busy: boolean;
  browse: (path: string) => Promise<FolderListing>;
  onOpenFolder: (path: string, create: boolean) => Promise<void>;
  /** Close without changing folder. Omitted while no folder is open. */
  onCancel?: () => void;
}

/**
 * Lets the user open an existing host folder, or create a new one, as the Studio workspace.
 */
export function WorkspacePicker({
  open,
  initialPath,
  currentRoot,
  busy,
  browse,
  onOpenFolder,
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

  return (
    <div className="workspace-picker-backdrop" role="presentation">
      <section
        className="workspace-picker"
        role="dialog"
        aria-modal="true"
        aria-labelledby="workspace-picker-title"
      >
        <header className="workspace-picker-header">
          <h2 id="workspace-picker-title">Open a folder</h2>
          <p className="workspace-picker-hint">
            {currentRoot
              ? `Open now: ${currentRoot}`
              : "Pick the project folder the agent should work in, or create a new one."}
          </p>
        </header>

        <form className="workspace-picker-row" onSubmit={handleOpenSubmit}>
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
          <button type="submit" className="btn-primary" disabled={busy || !pathInput.trim()}>
            {busy ? "Opening..." : "Open"}
          </button>
        </form>

        {error ? (
          <div className="workspace-picker-error" role="alert">
            {error}
          </div>
        ) : null}

        <ul className="workspace-picker-list" aria-label="Folders">
          {listing?.parent ? (
            <li>
              <button
                type="button"
                className="workspace-picker-item"
                onClick={() => void loadListing(listing.parent ?? "")}
              >
                ..
              </button>
            </li>
          ) : null}
          {listing?.entries.map((entry) => (
            <li key={entry.path}>
              <button
                type="button"
                className="workspace-picker-item"
                onClick={() => void loadListing(entry.path)}
                onDoubleClick={() => void submit(entry.path, false)}
              >
                {entry.name}/
              </button>
            </li>
          ))}
          {listing && listing.entries.length === 0 ? (
            <li className="workspace-picker-empty">No subfolders.</li>
          ) : null}
          {listing?.truncated ? (
            <li className="workspace-picker-empty">Showing the first folders only.</li>
          ) : null}
        </ul>

        <form className="workspace-picker-row" onSubmit={handleCreateSubmit}>
          <label htmlFor="workspace-new-folder" className="sr-only">
            New folder name
          </label>
          <input
            id="workspace-new-folder"
            className="token-input workspace-picker-path"
            value={newFolderName}
            onChange={(ev) => setNewFolderName(ev.target.value)}
            placeholder="New folder name"
            autoComplete="off"
            spellCheck={false}
          />
          <button
            type="submit"
            className="btn-secondary"
            disabled={busy || !newFolderName.trim()}
          >
            Create and open
          </button>
        </form>

        {onCancel ? (
          <footer className="workspace-picker-footer">
            <button type="button" className="btn-secondary" onClick={onCancel}>
              Cancel
            </button>
          </footer>
        ) : null}
      </section>
    </div>
  );
}
