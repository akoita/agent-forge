import { useCallback, useEffect, useRef, useState } from "react";
import type { ACPTransport, AttributionRange, AttributionTurn } from "../types/acp";
import type { Notices } from "./notices";

/** One run of agent lines in the open file, with what the hover shows. */
export interface AgentLineMark extends AttributionRange {
  prompt: string;
  verification: AttributionTurn["verification"];
}

export interface AttributionOptions {
  acp: ACPTransport;
  sessionId: string | null;
  /** The open file, relative to the folder. */
  path: string | null;
  /** Changes when the folder may have changed: a turn ended, a hunk was reviewed, a rewind. */
  version: unknown;
  notices: Notices;
}

/** Join each range with its turn's prompt and verification. */
export function markLines(ranges: AttributionRange[], turns: AttributionTurn[]): AgentLineMark[] {
  const byTurn = new Map(turns.map((t) => [t.turn, t]));
  return ranges.map((range) => ({
    ...range,
    prompt: byTurn.get(range.turn)?.prompt ?? "",
    verification: byTurn.get(range.turn)?.verification ?? null,
  }));
}

/**
 * Lines of the open file the agent wrote in this conversation (ADR-034 §5).
 * The bridge keeps the marks, so they survive reloads; a commit or
 * `clear()` removes them.
 */
export function useAttribution({ acp, sessionId, path, version, notices }: AttributionOptions) {
  const [marks, setMarks] = useState<AgentLineMark[]>([]);
  const keyRef = useRef("");
  const { reportError, setStatus } = notices;

  const load = useCallback(async () => {
    const key = sessionId && path ? `${sessionId}\0${path}` : "";
    keyRef.current = key;
    if (!key || !acp.attribution || !sessionId || !path) {
      setMarks([]);
      return;
    }
    try {
      const result = await acp.attribution(sessionId, path);
      if (keyRef.current === key) setMarks(result.enabled ? markLines(result.ranges, result.turns) : []);
    } catch {
      // A file outside the folder or a bridge without checkpoints has no marks.
      if (keyRef.current === key) setMarks([]);
    }
  }, [acp, sessionId, path]);

  useEffect(() => {
    void load();
  }, [load, version]);

  const clear = useCallback(async () => {
    if (!sessionId || !acp.clearAttribution) return;
    try {
      await acp.clearAttribution(sessionId);
      setStatus("Cleared the agent's line marks");
    } catch (err) {
      reportError(err, "Failed to clear the agent's line marks.");
    }
    await load();
  }, [acp, sessionId, load, reportError, setStatus]);

  return {
    marks,
    supported: Boolean(acp.attribution),
    canClear: Boolean(sessionId && acp.clearAttribution),
    load,
    clear,
  };
}

export type AttributionStore = ReturnType<typeof useAttribution>;
