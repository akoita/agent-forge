import { useEffect, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  CircleSlash,
  Clock,
  FileDown,
  GitMerge,
  GitPullRequest,
  Loader2,
  MessageSquareText,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import type { SuperThread, ThreadStatus } from "../types/workspace";

type Tone = "neutral" | "info" | "warn" | "danger" | "success" | "muted";

export interface StatusLook {
  label: string;
  tone: Tone;
  icon: ReactNode;
}

export const ICON = 14;

/** Label, color and icon of a thread status, shared by rows, badges and counts. */
export function statusLook(
  status: ThreadStatus,
  unchecked = false,
  noChange = false,
  landed = "",
  needsPull = false,
): StatusLook {
  switch (status) {
    case "queued":
      return { label: "Queued", tone: "neutral", icon: <Clock size={ICON} /> };
    case "running":
      return { label: "Working", tone: "info", icon: <Loader2 size={ICON} className="super-spin" /> };
    case "checking":
      return {
        label: "Checking",
        tone: "info",
        icon: <Loader2 size={ICON} className="super-spin" />,
      };
    case "needs_you":
      return { label: "Needs you", tone: "warn", icon: <ShieldAlert size={ICON} /> };
    case "ready":
      return unchecked
        ? { label: "Ready, unchecked", tone: "warn", icon: <AlertTriangle size={ICON} /> }
        : { label: "Ready", tone: "success", icon: <CheckCircle2 size={ICON} /> };
    case "answered":
      return { label: "Answered", tone: "success", icon: <MessageSquareText size={ICON} /> };
    case "conflict":
      return { label: "Conflict", tone: "warn", icon: <GitMerge size={ICON} /> };
    case "merged":
      if (noChange) return { label: "Nothing to change", tone: "muted", icon: <CheckCircle2 size={ICON} /> };
      if (landed === "applied") return { label: "Applied, not committed", tone: "success", icon: <FileDown size={ICON} /> };
      if (needsPull) return { label: "Merged on GitHub", tone: "info", icon: <GitPullRequest size={ICON} /> };
      return { label: "Merged", tone: "success", icon: <GitMerge size={ICON} /> };
    case "failed":
      return { label: "Failed", tone: "danger", icon: <XCircle size={ICON} /> };
    case "cancelled":
      return { label: "Cancelled", tone: "muted", icon: <CircleSlash size={ICON} /> };
  }
}

const ACTIVE: ReadonlySet<ThreadStatus> = new Set(["queued", "running", "checking"]);

export function isActive(thread: Pick<SuperThread, "status" | "live">): boolean {
  return ACTIVE.has(thread.status) || thread.live;
}

/** "45s", "3m", "1h 5m": how long a thread has run, or ran. */
export function formatElapsed(startedAt: number | null, endedAt: number | null, now: number): string {
  if (!startedAt) return "";
  const seconds = Math.max(0, Math.round((endedAt ?? now) - startedAt));
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

export function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (!active) return undefined;
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => window.clearInterval(timer);
  }, [active]);
  return now;
}
