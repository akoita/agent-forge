import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ACPTransport, ChangedFile, ChangesResult } from "../types/acp";
import type { Notices } from "./notices";

const EMPTY: ChangesResult = { enabled: false, baseId: null, files: [], turns: [] };

export interface ChangesOptions {
  acp: ACPTransport;
  sessionId: string | null;
  /** False while a turn runs; the list is reloaded when it ends. */
  idle: boolean;
  notices: Notices;
  /** Called after a reject changed files in the folder. */
  reloadWorkspace: () => Promise<void>;
}

/**
 * The agent's changes the user has not reviewed yet, hunk by hunk (ADR-034).
 * Accepting a hunk marks it reviewed; rejecting it reverses it in the folder.
 */
export function useChanges({ acp, sessionId, idle, notices, reloadWorkspace }: ChangesOptions) {
  const [result, setResult] = useState<ChangesResult>(EMPTY);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const sessionRef = useRef(sessionId);
  sessionRef.current = sessionId;
  const supported = Boolean(acp.changes && acp.reviewHunks);
  const { reportError, setStatus } = notices;

  const load = useCallback(async (): Promise<ChangesResult | null> => {
    const sid = sessionRef.current;
    if (!sid || !acp.changes) {
      setResult(EMPTY);
      return null;
    }
    setLoading(true);
    try {
      const next = await acp.changes(sid);
      if (sessionRef.current === sid) setResult(next);
      return next;
    } catch (err) {
      reportError(err, "Failed to load the agent's changes.");
      return null;
    } finally {
      setLoading(false);
    }
  }, [acp, reportError]);

  // A new conversation, or the end of a turn, can change what is unreviewed.
  useEffect(() => {
    if (idle) void load();
  }, [idle, sessionId, load]);

  const review = useCallback(
    async (hunkIds: string[], accept: boolean): Promise<boolean> => {
      const sid = sessionRef.current;
      if (!sid || !acp.reviewHunks || hunkIds.length === 0) return false;
      setBusy(true);
      try {
        const { applied, stale } = await acp.reviewHunks(sid, hunkIds, accept);
        const verb = accept ? "Accepted" : "Rejected";
        const count = `${applied.length} change${applied.length === 1 ? "" : "s"}`;
        setStatus(
          stale.length
            ? `${verb} ${count}; ${stale.length} changed since it was listed, so it was left alone`
            : `${verb} ${count}`,
        );
        if (!accept && applied.length) await reloadWorkspace();
        return stale.length === 0;
      } catch (err) {
        reportError(err, accept ? "Failed to accept the change." : "Failed to reject the change.");
        return false;
      } finally {
        setBusy(false);
        await load();
      }
    },
    [acp, load, reloadWorkspace, reportError, setStatus],
  );

  const setStaged = useCallback(
    async (enabled: boolean, discard = false) => {
      const sid = sessionRef.current;
      if (!sid || !acp.setStaged) return;
      setBusy(true);
      try {
        await acp.setStaged(sid, enabled, discard);
        setStatus(
          enabled
            ? "Staged mode on: the agent works in a copy until you accept its changes"
            : discard
              ? "Staged mode off: staged changes discarded"
              : "Staged mode off",
        );
      } catch (err) {
        reportError(err, "Failed to switch staged mode.");
      } finally {
        setBusy(false);
        await load();
      }
    },
    [acp, load, reportError, setStatus],
  );

  const hunkCount = useMemo(() => result.files.reduce((sum, f) => sum + f.hunks.length, 0), [result.files]);
  const reset = useCallback(() => setResult(EMPTY), []);

  return {
    /** The bridge can list and review hunks for this conversation. */
    enabled: supported && result.enabled,
    files: result.files as ChangedFile[],
    turns: result.turns,
    staged: Boolean(result.staged),
    workDir: result.workDir ?? "",
    worktreeBranch: result.worktree?.branch ?? "",
    canStage: Boolean(acp.setStaged),
    setStaged,
    hunkCount,
    loading,
    busy,
    load,
    review,
    reset,
  };
}

export type ChangesStore = ReturnType<typeof useChanges>;
