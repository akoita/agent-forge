import { useCallback, useEffect, useRef, useState } from "react";
import type { SessionNotifications } from "../components/SessionSidebar";

export type AlertKind = "done" | "failed" | "waiting";

export interface SessionAlert {
  kind: AlertKind;
  title: string;
}

interface AlertInputs {
  /** Sessions with a turn running. */
  runningIds: string[];
  /** Approvals waiting across sessions. */
  waiting: number;
  /** The open session's title, for approvals. */
  sessionTitle: string;
  /** A session's title and whether its latest turn failed, read when its turn ends. */
  describe: (sessionId: string) => { title: string; failed: boolean };
  /** The user turned notifications on (saved with the layout on the bridge). */
  wanted: boolean;
  setWanted: (on: boolean) => void;
}

/** Text for a browser notification. */
export function alertText(alert: SessionAlert): { title: string; body: string } {
  switch (alert.kind) {
    case "waiting":
      return { title: "Agent Forge needs you", body: `${alert.title}: an approval is waiting.` };
    case "failed":
      return { title: "Turn failed", body: `${alert.title}: the turn ended with an error.` };
    case "done":
      return { title: "Turn finished", body: `${alert.title}: the agent is done.` };
  }
}

/** The page title with an unseen-alert count in front, like "(2) Agent Forge Studio". */
export function badgedTitle(base: string, count: number): string {
  const clean = base.replace(/^\(\d+\)\s+/, "");
  return count > 0 ? `(${count}) ${clean}` : clean;
}

function notificationApi(): typeof Notification | null {
  return typeof window !== "undefined" && "Notification" in window ? window.Notification : null;
}

function pageHidden(): boolean {
  return typeof document !== "undefined" && (document.hidden || !document.hasFocus());
}

/**
 * Tells the user when a turn ends, fails or needs an approval while Studio is
 * in the background: a count on the browser tab, and a system notification
 * once they turn notifications on. Nothing fires while they are looking.
 */
export function useSessionAlerts({
  runningIds,
  waiting,
  sessionTitle,
  describe,
  wanted,
  setWanted,
}: AlertInputs): SessionNotifications {
  const api = notificationApi();
  const [permission, setPermission] = useState<NotificationPermission>(() => api?.permission ?? "denied");
  const unseenRef = useRef(0);
  const prevRunning = useRef<string[]>(runningIds);
  const describeRef = useRef(describe);
  describeRef.current = describe;
  const prevWaiting = useRef(waiting);
  const enabled = wanted && permission === "granted";

  const fire = useCallback(
    (alert: SessionAlert) => {
      if (!pageHidden()) return;
      unseenRef.current += 1;
      document.title = badgedTitle(document.title, unseenRef.current);
      if (!enabled || !api) return;
      const { title, body } = alertText(alert);
      try {
        const note = new api(title, { body, tag: `agentforge-${alert.kind}` });
        note.onclick = () => {
          window.focus();
          note.close();
        };
      } catch {
        // Some browsers only allow notifications from a service worker; the tab count still shows.
      }
    },
    [api, enabled],
  );

  const runningKey = [...runningIds].sort().join(" ");
  useEffect(() => {
    const now = new Set(runningIds);
    for (const id of prevRunning.current) {
      if (now.has(id)) continue;
      const { title, failed } = describeRef.current(id);
      fire({ kind: failed ? "failed" : "done", title });
    }
    prevRunning.current = runningIds;
    // runningKey stands for runningIds.
  }, [fire, runningKey]);

  useEffect(() => {
    if (waiting > prevWaiting.current) fire({ kind: "waiting", title: sessionTitle });
    prevWaiting.current = waiting;
  }, [fire, sessionTitle, waiting]);

  useEffect(() => {
    const clear = () => {
      if (pageHidden() || unseenRef.current === 0) return;
      unseenRef.current = 0;
      document.title = badgedTitle(document.title, 0);
    };
    document.addEventListener("visibilitychange", clear);
    window.addEventListener("focus", clear);
    return () => {
      document.removeEventListener("visibilitychange", clear);
      window.removeEventListener("focus", clear);
    };
  }, []);

  const onToggle = useCallback(() => {
    const next = !enabled;
    setWanted(next);
    if (next && api && api.permission === "default") {
      void api.requestPermission().then(setPermission);
    } else if (api) {
      setPermission(api.permission);
    }
  }, [api, enabled, setWanted]);

  return {
    supported: Boolean(api),
    enabled,
    blocked: Boolean(api) && permission === "denied",
    onToggle,
  };
}
