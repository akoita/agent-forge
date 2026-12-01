import { useCallback, useEffect, useMemo, useState } from "react";
import type { GitStatusEntry, TreeEntry, WorkspaceTransport } from "../types/workspace";

const WATCH_BATCH_MS = 150;

/**
 * The folder's file tree and git status. `syncTabs` re-reads open files, so a
 * reload also refreshes what the editor shows.
 */
export function useWorkspaceTree(
  client: WorkspaceTransport,
  syncTabs: (onlyPaths?: ReadonlySet<string>) => Promise<void>,
  watching: boolean,
) {
  const [entries, setEntries] = useState<TreeEntry[]>([]);
  const [branch, setBranch] = useState("");
  const [gitEntries, setGitEntries] = useState<GitStatusEntry[]>([]);

  const refreshGit = useCallback(async () => {
    const status = await client.getGitStatus();
    setBranch(status.branch);
    setGitEntries(status.entries);
  }, [client]);

  const loadWorkspace = useCallback(async () => {
    const [tree] = await Promise.all([client.listTree("", 6), refreshGit()]);
    setEntries(tree);
    await syncTabs();
  }, [client, refreshGit, syncTabs]);

  const reset = useCallback(() => {
    setEntries([]);
    setBranch("");
    setGitEntries([]);
  }, []);

  // Live file sync: follow disk changes while a folder is open, batching bursts.
  useEffect(() => {
    if (!watching || !client.watchWorkspace) {
      return;
    }
    let pending = new Set<string>();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const flush = (): void => {
      const paths = pending;
      pending = new Set<string>();
      timer = undefined;
      void Promise.all([client.listTree("", 6).then(setEntries), refreshGit(), syncTabs(paths)]).catch(() => {
        // A failed refresh is retried on the next change event.
      });
    };
    const stop = client.watchWorkspace((change) => {
      for (const path of [...change.added, ...change.modified, ...change.deleted]) {
        pending.add(path);
      }
      if (timer === undefined) {
        timer = setTimeout(flush, WATCH_BATCH_MS);
      }
    });
    return () => {
      stop();
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [client, refreshGit, syncTabs, watching]);

  const gitStatusMap = useMemo(() => new Map(gitEntries.map((item) => [item.path, item])), [gitEntries]);

  return { entries, branch, gitStatusMap, loadWorkspace, refreshGit, reset };
}

export type WorkspaceTree = ReturnType<typeof useWorkspaceTree>;
