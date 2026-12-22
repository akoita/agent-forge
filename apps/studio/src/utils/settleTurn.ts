import type { ToolCallEntry } from "../components/ToolCallCard";

/** Shown on a step that was still running when its turn ended. */
export const UNFINISHED_STEP_NOTE = "Did not finish: the turn ended before this step returned.";
/** Shown when the page lost its connection to the bridge. */
export const CONNECTION_LOST_NOTE = "Lost the connection to Agent Forge Studio. Reconnecting…";
/** Shown when the bridge came back with a different token. */
export const BRIDGE_RESTARTED_NOTE =
  "This browser is no longer signed in to Agent Forge Studio. Open the link it printed in the terminal, or paste its token above.";

/**
 * Mark steps that are still running as failed with a note.
 *
 * A turn can end without the last tool reporting back: Stop, a dropped
 * connection, or a bridge restart. Without this, the step keeps a spinner and
 * a ticking timer forever. Returns the same array when nothing was running.
 */
export function settleUnfinishedSteps<T extends { kind: string }>(items: T[], note = UNFINISHED_STEP_NOTE): T[] {
  let changed = false;
  const next = items.map((item) => {
    if (item.kind !== "tool") return item;
    const tool = item as unknown as ToolCallEntry;
    if (tool.status !== "in_progress" && tool.status !== "pending") return item;
    changed = true;
    const shown = tool.liveOutput ? `${tool.liveOutput.replace(/\s+$/, "")}\n\n${note}` : note;
    const settled: ToolCallEntry = {
      ...tool,
      status: "failed",
      content: [...tool.content, { type: "content", content: { type: "text", text: shown } }],
    };
    return settled as unknown as T;
  });
  return changed ? next : items;
}
