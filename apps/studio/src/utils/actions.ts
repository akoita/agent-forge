import type { TimelineEntry } from "../hooks/useAcpSession";
import type { SessionInfo } from "../types/acp";
import { fuzzyMatchScore } from "./fuzzy";

/** A key combination: `mod` is Ctrl, or Cmd on macOS. */
export interface KeyChord {
  mod?: boolean;
  shift?: boolean;
  alt?: boolean;
  /** `KeyboardEvent.key`, compared case-insensitively. */
  key: string;
}

/**
 * One thing Studio can do. The palette, the shortcut handler and the
 * shortcuts view all read the same list, so an action is defined once.
 */
export interface StudioAction {
  id: string;
  title: string;
  category: string;
  /** Shown in the palette and the shortcuts view; also bound when present. */
  keys?: KeyChord;
  /** False hides the action from the palette and ignores its shortcut. */
  enabled: boolean;
  run: () => void;
}

const IS_MAC = typeof navigator !== "undefined" && /mac/i.test(navigator.platform ?? "");

/** Human label for a chord, such as `Ctrl+Shift+P` or `⌘⇧P`. */
export function formatChord(keys: KeyChord, mac = IS_MAC): string {
  const key = keys.key.length === 1 ? keys.key.toUpperCase() : keys.key;
  if (mac) {
    return `${keys.mod ? "⌘" : ""}${keys.alt ? "⌥" : ""}${keys.shift ? "⇧" : ""}${key}`;
  }
  return [keys.mod && "Ctrl", keys.alt && "Alt", keys.shift && "Shift", key].filter(Boolean).join("+");
}

/** Whether `event` presses exactly `keys`. */
export function matchesChord(
  event: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "shiftKey" | "altKey">,
  keys: KeyChord,
): boolean {
  const mod = event.ctrlKey || event.metaKey;
  return (
    Boolean(keys.mod) === mod &&
    Boolean(keys.shift) === event.shiftKey &&
    Boolean(keys.alt) === event.altKey &&
    event.key.toLowerCase() === keys.key.toLowerCase()
  );
}

/** The first enabled action bound to `event`, if any. */
export function actionForEvent(
  actions: StudioAction[],
  event: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "shiftKey" | "altKey">,
): StudioAction | undefined {
  return actions.find((a) => a.enabled && a.keys && matchesChord(event, a.keys));
}

/** Something from the session's history the palette can jump to. */
export interface HistoryItem {
  id: string;
  kind: "prompt" | "file" | "command" | "session";
  label: string;
  detail?: string;
  /** Prompt text, file path, command line or session id. */
  value: string;
}

function commandOf(rawInput: unknown): string {
  const input = rawInput as { command?: unknown } | null | undefined;
  return typeof input?.command === "string" ? input.command : "";
}

/**
 * Past prompts, files the agent touched and commands it ran in this
 * conversation (newest first, without repeats), then other conversations.
 */
export function collectHistory(timeline: TimelineEntry[], sessions: SessionInfo[], activeSessionId: string | null): HistoryItem[] {
  const items: HistoryItem[] = [];
  const seen = new Set<string>();
  const push = (item: HistoryItem): void => {
    const key = `${item.kind}:${item.value}`;
    if (!item.value.trim() || seen.has(key)) return;
    seen.add(key);
    items.push(item);
  };
  for (const entry of [...timeline].reverse()) {
    if (entry.kind === "user") {
      push({ id: `p-${entry.id}`, kind: "prompt", label: entry.text, value: entry.text });
    } else if (entry.kind === "tool") {
      const command = commandOf(entry.rawInput);
      if (command) {
        push({ id: `c-${entry.id}`, kind: "command", label: command, value: command });
      }
      for (const loc of entry.locations) {
        push({ id: `f-${entry.id}-${loc.path}`, kind: "file", label: loc.path, value: loc.path });
      }
      for (const block of entry.content) {
        if (block.type === "diff") {
          push({ id: `d-${entry.id}-${block.path}`, kind: "file", label: block.path, detail: "edited", value: block.path });
        }
      }
    } else if (entry.kind === "receipt") {
      for (const file of entry.receipt.files) {
        push({ id: `r-${entry.id}-${file.path}`, kind: "file", label: file.path, detail: "edited", value: file.path });
      }
    }
  }
  for (const session of sessions) {
    if (session.sessionId === activeSessionId) continue;
    push({
      id: `s-${session.sessionId}`,
      kind: "session",
      label: session.title || session.sessionId,
      detail: session.updatedAt ? new Date(session.updatedAt).toLocaleString() : undefined,
      value: session.sessionId,
    });
  }
  return items;
}

/** History matches need every query word as a substring; earlier hits score higher. */
function wordScore(query: string, label: string): number {
  const text = label.toLowerCase();
  let score = 100;
  for (const word of query.toLowerCase().split(/\s+/).filter(Boolean)) {
    const at = text.indexOf(word);
    if (at < 0) return -1;
    score -= Math.min(at, 50) * 0.5;
  }
  return score;
}

export type PaletteItem =
  | { type: "action"; action: StudioAction; score: number }
  | { type: "history"; item: HistoryItem; score: number };

/**
 * Actions matching `query`, then history matches. With an empty query, all
 * enabled actions in registry order; history needs a query.
 */
export function searchPalette(query: string, actions: StudioAction[], history: HistoryItem[], limit = 40): PaletteItem[] {
  const q = query.trim();
  const acts: PaletteItem[] = actions
    .filter((a) => a.enabled)
    .map((action) => ({
      type: "action" as const,
      action,
      score: fuzzyMatchScore(q, `${action.category}: ${action.title}`),
    }))
    .filter((r) => r.score >= 0);
  if (q) {
    acts.sort((a, b) => b.score - a.score);
  }
  const hist: PaletteItem[] = q
    ? history
        .map((item) => ({ type: "history" as const, item, score: wordScore(q, item.label) }))
        .filter((r) => r.score >= 0)
        .sort((a, b) => b.score - a.score)
    : [];
  return [...acts, ...hist].slice(0, limit);
}
