import { useCallback, useRef, useState } from "react";
import type { MemoryEntry, MemoryResponse, NoteSuggestion, WorkspaceTransport } from "../types/workspace";
import type { Notices } from "./notices";

const DEFAULT_MEMORY_PATH = ".agent-forge/memory.md";

/** Repository memory entries, and the calls that change them. */
export function useMemoryStore(client: WorkspaceTransport, notices: Notices, reloadWorkspace: () => Promise<void>) {
  const [entries, setEntries] = useState<MemoryEntry[]>([]);
  const [suggestions, setSuggestions] = useState<NoteSuggestion[]>([]);
  const [kept, setKept] = useState<Record<string, string>>({});
  const [path, setPath] = useState(DEFAULT_MEMORY_PATH);
  const [loading, setLoading] = useState(false);
  const { reportError } = notices;
  // An answer about another folder than the one on screen is dropped.
  const latest = useRef(client);
  latest.current = client;

  const run = useCallback(
    async (call: (() => Promise<MemoryResponse>) | undefined, fallback: string, reload: boolean) => {
      if (!call) return;
      setLoading(true);
      try {
        const resp = await call();
        if (latest.current !== client) return;
        if (!reload) setPath(resp.path || DEFAULT_MEMORY_PATH);
        setEntries(resp.entries);
        setSuggestions(resp.suggestions ?? []);
        setKept(resp.kept ?? {});
        if (reload) await reloadWorkspace();
      } catch (err) {
        reportError(err, fallback);
      } finally {
        setLoading(false);
      }
    },
    [client, reloadWorkspace, reportError],
  );

  const load = useCallback(
    () => run(client.listMemory?.bind(client), "Failed to load repository memory.", false),
    [client, run],
  );
  const add = useCallback(
    (text: string, category: string) =>
      run(client.addMemory ? () => client.addMemory!(text, category) : undefined, "Failed to add memory entry.", true),
    [client, run],
  );
  const remove = useCallback(
    (entryId: string) =>
      run(client.removeMemory ? () => client.removeMemory!(entryId) : undefined, "Failed to remove memory entry.", true),
    [client, run],
  );
  const clear = useCallback(
    () => run(client.clearMemory?.bind(client), "Failed to clear memory.", true),
    [client, run],
  );
  /** Save a suggested note, or drop it. */
  const answer = useCallback(
    (suggestionId: string, keep: boolean) =>
      run(
        client.answerNote ? () => client.answerNote!(suggestionId, keep) : undefined,
        keep ? "Failed to save the note." : "Failed to dismiss the note.",
        true,
      ),
    [client, run],
  );
  const reset = useCallback(() => {
    setEntries([]);
    setSuggestions([]);
    setKept({});
  }, []);

  return { entries, suggestions, kept, path, loading, load, add, remove, clear, answer, reset };
}

export type MemoryStore = ReturnType<typeof useMemoryStore>;
