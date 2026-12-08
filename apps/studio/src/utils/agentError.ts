import type { AgentErrorInfo } from "../types/acp";

type Raw = Record<string, unknown>;

const text = (raw: Raw, key: string): string => (typeof raw[key] === "string" ? (raw[key] as string) : "");

/** Read an error card from `_meta.agentForge.error` or a JSON-RPC error's `data.agentForge.error`. */
export function parseAgentError(container: unknown): AgentErrorInfo | null {
  const raw = (container as { agentForge?: { error?: unknown } } | undefined)?.agentForge?.error;
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const r = raw as Raw;
  const title = text(r, "title");
  if (!title) {
    return null;
  }
  const actions = Array.isArray(r.actions)
    ? (r.actions as unknown[]).flatMap((a) => {
        const item = a as Raw;
        return typeof item?.id === "string"
          ? [{ id: item.id, label: typeof item.label === "string" ? item.label : item.id }]
          : [];
      })
    : [];
  const journal = r.journal as Raw | undefined;
  return {
    code: text(r, "code") || "unknown",
    title,
    cause: text(r, "cause"),
    actions,
    detail: text(r, "detail"),
    ...(text(r, "runId") ? { runId: text(r, "runId") } : {}),
    ...(journal && typeof journal.path === "string" && typeof journal.seq === "number"
      ? { journal: { path: journal.path, seq: journal.seq } }
      : {}),
    ...(text(r, "image") ? { image: text(r, "image") } : {}),
  };
}

/** A plain error as a card, for failures the agent did not describe. */
export function genericAgentError(message: string): AgentErrorInfo {
  return {
    code: "unknown",
    title: "The turn failed",
    cause: message,
    actions: [{ id: "retry", label: "Try again" }],
    detail: "",
  };
}
