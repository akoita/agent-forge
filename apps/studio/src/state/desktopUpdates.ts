import { useEffect, useSyncExternalStore } from "react";

/** The update the desktop app reports; see `apps/desktop/src/updates.ts`. */
export interface UpdateState {
  current: string;
  version: string | null;
  notesUrl: string | null;
  phase: "none" | "available" | "downloading" | "waiting" | "installing";
  progress: number;
  waitsFor: "agents" | "unsaved" | null;
  lastCheck: "ok" | "failed" | null;
  checking: boolean;
  automatic: boolean;
}

export interface DesktopUpdates {
  state(): Promise<UpdateState | null>;
  onState(listener: (state: UpdateState) => void): () => void;
  check(): Promise<unknown>;
  update(): Promise<unknown>;
  cancel(): Promise<unknown>;
  setAutomatic(on: boolean): Promise<unknown>;
  setUnsaved(unsaved: boolean): Promise<unknown>;
}

declare global {
  interface Window {
    /** Set by the desktop app's preload script; absent in a browser. */
    agentForgeDesktop?: {
      updates: DesktopUpdates;
      /** Asks first when agents run or `unsaved` is true. Missing in apps up to 0.23. */
      quit?(unsaved: boolean): Promise<unknown>;
    };
  }
}

const REPORT_MS = 500;

let state: UpdateState | null = null;
const listeners = new Set<() => void>();
/** One per open project: whether it holds edits or a prompt that a restart would lose. */
const unsavedChecks = new Set<() => boolean>();
let stopListening: (() => void) | null = null;
let reporting: number | undefined;

function hasUnsavedWork(): boolean {
  return [...unsavedChecks].some((check) => check());
}

function quit(): void {
  void window.agentForgeDesktop?.quit?.(hasUnsavedWork()).catch(() => undefined);
}

/** Quits the desktop app; undefined in a browser, where a page cannot close itself. */
export function desktopQuit(): (() => void) | undefined {
  return window.agentForgeDesktop?.quit ? quit : undefined;
}

function report(updates: DesktopUpdates): void {
  void updates.setUnsaved(hasUnsavedWork()).catch(() => undefined);
}

function receive(updates: DesktopUpdates, next: UpdateState | null): void {
  state = next;
  // The app restarts by itself in these phases, so it must know what a restart would lose.
  const restartsSoon = next?.phase === "downloading" || next?.phase === "waiting";
  if (restartsSoon && reporting === undefined) {
    report(updates);
    reporting = window.setInterval(() => report(updates), REPORT_MS);
  } else if (!restartsSoon && reporting !== undefined) {
    window.clearInterval(reporting);
    reporting = undefined;
  }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  const updates = window.agentForgeDesktop?.updates;
  if (updates && !stopListening) {
    let pushed = false;
    stopListening = updates.onState((next) => {
      pushed = true;
      receive(updates, next);
    });
    void updates
      .state()
      .then((now) => {
        if (!pushed && stopListening) receive(updates, now);
      })
      .catch(() => undefined);
  }
  return () => {
    listeners.delete(listener);
    if (listeners.size > 0) return;
    stopListening?.();
    stopListening = null;
    window.clearInterval(reporting);
    reporting = undefined;
    state = null;
  };
}

/** The desktop app's update, or null in a browser and in an app that cannot update itself. */
export function useDesktopUpdate(): { state: UpdateState; updates: DesktopUpdates } | null {
  const now = useSyncExternalStore(subscribe, () => state);
  const updates = window.agentForgeDesktop?.updates;
  return now && updates ? { state: now, updates } : null;
}

/** Tell the app, before it restarts or quits, whether this project has work that is not saved. */
export function useUnsavedCheck(check: () => boolean): void {
  useEffect(() => {
    unsavedChecks.add(check);
    return () => void unsavedChecks.delete(check);
  }, [check]);
}
