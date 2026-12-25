import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { GitStatusEntry, GitStatusResponse, TreeEntry, WorkspaceTransport } from "../types/workspace";

const WATCH_BATCH_MS = 150;
/** The file watcher skips `.git`, so commits and checkouts are picked up by polling. */
const GIT_POLL_MS = 15_000;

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
  // The whole status, for the repository card in the top bar.
  const [git, setGit] = useState<GitStatusResponse | null>(null);

  // An answer about another folder than the one on screen is dropped.
  const latest = useRef(client);
  latest.current = client;

  const showGit = useCallback(
    (status: GitStatusResponse) => {
      if (latest.current !== client) return;
      setBranch(status.branch);
      setGitEntries(status.entries);
      setGit(status);
    },
    [client],
  );

  const refreshGit = useCallback(async () => showGit(await client.getGitStatus()), [client, showGit]);

  /** Ask the remote for newer commits. Returns why it could not be asked, or "". */
  const checkRemote = useCallback(async () => {
    if (!client.checkGitRemote) {
      await refreshGit();
      return "";
    }
    const status = await client.checkGitRemote();
    showGit(status);
    return status.check_note ?? "";
  }, [client, refreshGit, showGit]);

  const loadMerged = useMemo(() => client.getMergedChanges?.bind(client), [client]);
  const loadFactory = useMemo(() => client.getFactoryReport?.bind(client), [client]);

  const loadWorkspace = useCallback(async () => {
    if (latest.current !== client) return;
    const [tree] = await Promise.all([client.listTree("", 6), refreshGit()]);
    if (latest.current !== client) return;
    setEntries(tree);
    await syncTabs();
  }, [client, refreshGit, syncTabs]);

  const reset = useCallback(() => {
    setEntries([]);
    setBranch("");
    setGitEntries([]);
    setGit(null);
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
      void Promise.all([client.listTree("", 6).then((tree) => latest.current === client && setEntries(tree)), refreshGit(), syncTabs(paths)]).catch(() => {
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

  // Commits, checkouts and fetches change only `.git`, which the watcher skips:
  // poll while the tab is visible, and refresh when the window regains focus.
  useEffect(() => {
    if (!watching) return;
    const refresh = (): void => {
      if (document.visibilityState === "visible") void refreshGit().catch(() => undefined);
    };
    const timer = setInterval(refresh, GIT_POLL_MS);
    window.addEventListener("focus", refresh);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [refreshGit, watching]);

  const gitStatusMap = useMemo(() => new Map(gitEntries.map((item) => [item.path, item])), [gitEntries]);

  return { entries, branch, git, gitStatusMap, loadWorkspace, refreshGit, checkRemote, loadMerged, loadFactory, reset };
}

export type WorkspaceTree = ReturnType<typeof useWorkspaceTree>;
