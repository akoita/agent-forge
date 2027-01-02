import { memo, useEffect, useRef, useState } from "react";
import type {
  DiffToolCallContent,
  ToolCallContentBlock,
  ToolCallKind,
  ToolCallLocation,
  ToolCallStatus,
} from "../types/acp";
import {
  changeCounts,
  commandOf,
  diffsOf,
  displayPath,
  formatDuration,
  headline,
  lineDiff,
} from "../utils/toolSummary";

export interface ToolCallEntry {
  kind: "tool";
  id: string;
  toolCallId: string;
  title: string;
  toolKind: ToolCallKind;
  status: ToolCallStatus;
  rawInput?: unknown;
  content: ToolCallContentBlock[];
  locations: ToolCallLocation[];
  rawOutput?: unknown;
  /** Output streamed while the command runs; the final content replaces it. */
  liveOutput?: string;
  /** When Studio saw the call start, in ms since the epoch. */
  startedAt?: number;
}

interface ToolCallCardProps {
  entry: ToolCallEntry;
  onOpenLocation: (path: string, line: number | null) => void;
  onReviewDiff?: (diff: DiffToolCallContent, entry: ToolCallEntry) => void;
}

function formatJson(value: unknown): string {
  if (typeof value === "string") {
    return value;
  }
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function detectBadge(title: string): "Code Mode" | "Subagent" | null {
  const lower = title.toLowerCase();
  if (lower.includes("[code-mode]") || title === "execute_code" || title === "search_tools") {
    return "Code Mode";
  }
  if (lower.includes("subagent") || title === "spawn_subagent") {
    return "Subagent";
  }
  return null;
}

function outputField(entry: ToolCallEntry, key: string): unknown {
  const raw = entry.rawOutput;
  return raw && typeof raw === "object" ? (raw as Record<string, unknown>)[key] : undefined;
}

function finalText(entry: ToolCallEntry): string {
  return entry.content
    .filter((block) => block.type === "content")
    .map((block) => (block.type === "content" ? block.content.text : ""))
    .join("\n");
}

const STATUS_ICON: Record<ToolCallStatus, string> = {
  pending: "○",
  in_progress: "○",
  completed: "✓",
  failed: "✗",
};

/** Seconds since ``startedAt``, refreshed every second while ``active``. */
function useElapsed(startedAt: number | undefined, active: boolean): number | null {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) {
      return;
    }
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active]);
  return active && startedAt !== undefined ? Math.max(0, now - startedAt) : null;
}

function CommandBody({ entry }: { entry: ToolCallEntry }) {
  const running = entry.status === "in_progress" || entry.status === "pending";
  const text = running ? entry.liveOutput ?? "" : finalText(entry) || entry.liveOutput || "";
  const preRef = useRef<HTMLPreElement>(null);
  useEffect(() => {
    const el = preRef.current;
    if (el && running) {
      el.scrollTop = el.scrollHeight;
    }
  }, [text, running]);
  const command = commandOf(entry);
  return (
    <pre
      ref={preRef}
      className="tool-pre tool-terminal"
      aria-label={`Output of ${command || entry.title}`}
      aria-live={running ? "polite" : undefined}
    >
      {command ? <span className="tool-terminal-prompt">{`$ ${command}\n`}</span> : null}
      {text || (running ? "" : "(no output)")}
      {running ? <span className="tool-terminal-cursor" aria-hidden="true" /> : null}
    </pre>
  );
}

function DiffBody({
  diff,
  entry,
  onReviewDiff,
}: {
  diff: DiffToolCallContent;
  entry: ToolCallEntry;
  onReviewDiff?: (diff: DiffToolCallContent, entry: ToolCallEntry) => void;
}) {
  const result = lineDiff(diff.oldText, diff.newText);
  return (
    <div className="tool-section">
      <div className="tool-diff-header-row">
        <span className="tool-section-label">
          Diff: {displayPath(diff.path)}{" "}
          <span className="diff-count-add">+{result.added}</span>{" "}
          <span className="diff-count-remove">−{result.removed}</span>
          {result.hunks > 1 ? ` · ${result.hunks} hunks` : ""}
        </span>
        {onReviewDiff ? (
          <button
            type="button"
            className="tool-location-link"
            onClick={() => onReviewDiff(diff, entry)}
          >
            Open in DiffEditor
          </button>
        ) : null}
      </div>
      <pre className="tool-pre tool-diff" aria-label={`Changes to ${displayPath(diff.path)}`}>
        {result.lines.map((line, idx) =>
          line.type === "gap" ? (
            <span key={idx} className="diff-line diff-gap">
              {"⋯\n"}
            </span>
          ) : (
            <span key={idx} className={`diff-line diff-${line.type}`}>
              {line.type === "add" ? "+ " : line.type === "remove" ? "- " : "  "}
              {line.text}
              {"\n"}
            </span>
          ),
        )}
      </pre>
    </div>
  );
}

function GenericBody({ entry }: { entry: ToolCallEntry }) {
  const text = finalText(entry);
  return (
    <>
      {entry.rawInput !== undefined && entry.rawInput !== null ? (
        <div className="tool-section">
          <div className="tool-section-label">Input</div>
          <pre className="tool-pre">{formatJson(entry.rawInput)}</pre>
        </div>
      ) : null}
      {text ? (
        <div className="tool-section">
          <div className="tool-section-label">Output</div>
          <pre className="tool-pre">{text}</pre>
        </div>
      ) : entry.rawOutput !== undefined && entry.rawOutput !== null ? (
        <div className="tool-section">
          <div className="tool-section-label">Output</div>
          <pre className="tool-pre">{formatJson(entry.rawOutput)}</pre>
        </div>
      ) : null}
    </>
  );
}

function ToolCallCardImpl({ entry, onOpenLocation, onReviewDiff }: ToolCallCardProps) {
  const running = entry.status === "in_progress" || entry.status === "pending";
  const isCommand = entry.toolKind === "execute" && Boolean(commandOf(entry));
  // Commands open while they run so their output is visible; failures stay open.
  const [userExpanded, setUserExpanded] = useState<boolean | null>(null);
  const expanded = userExpanded ?? ((isCommand && running) || entry.status === "failed");
  const badge = detectBadge(entry.title);
  const diffs = diffsOf(entry);
  const firstDiff = diffs[0];
  const line = headline(entry);
  const counts = entry.toolKind === "edit" ? changeCounts(entry) : null;
  const elapsed = useElapsed(entry.startedAt, running);
  const durationMs = outputField(entry, "duration_ms");
  const exitCode = outputField(entry, "exit_code");

  const meta: string[] = [];
  if (running && elapsed !== null && elapsed >= 1000) {
    meta.push(formatDuration(elapsed));
  }
  if (!running && isCommand && typeof exitCode === "number" && exitCode !== 0) {
    meta.push(`exit ${exitCode}`);
  }
  if (!running && typeof durationMs === "number") {
    meta.push(formatDuration(durationMs));
  }

  return (
    <div className={`tool-card tool-kind-${entry.toolKind} tool-status-${entry.status}`}>
      <button
        type="button"
        className="tool-card-header"
        aria-expanded={expanded}
        onClick={() => setUserExpanded(!expanded)}
      >
        <span className="tool-card-title-group">
          {running ? (
            <span className="activity-spinner tool-status-icon" role="img" aria-label="running" />
          ) : (
            <span
              className={`tool-status-icon status-${entry.status}`}
              role="img"
              aria-label={entry.status}
            >
              {STATUS_ICON[entry.status]}
            </span>
          )}
          {line.verb ? <span className="tool-verb">{line.verb}</span> : null}{" "}
          {line.code ? (
            <code className="tool-title tool-subject-code">{line.subject}</code>
          ) : (
            <span className="tool-title">{line.subject}</span>
          )}{" "}
          {counts && (counts.added || counts.removed) ? (
            <span className="tool-change-counts">
              <span className="diff-count-add">+{counts.added}</span>{" "}
              <span className="diff-count-remove">−{counts.removed}</span>
            </span>
          ) : null}{" "}
          {badge ? <span className="tool-feature-badge">{badge}</span> : null}
        </span>{" "}
        <span className="tool-card-meta">
          {meta.length > 0 ? <span className="tool-meta-text">{meta.join(" · ")}</span> : null}
        </span>
      </button>

      {entry.locations.length > 0 || (firstDiff && onReviewDiff) ? (
        <div className="tool-locations">
          {entry.locations.map((loc, idx) => (
            <button
              key={`${loc.path}-${loc.line ?? 0}-${idx}`}
              type="button"
              className="tool-location-link"
              onClick={() => onOpenLocation(loc.path, loc.line ?? null)}
            >
              {displayPath(loc.path)}
              {loc.line ? `:${loc.line}` : ""}
            </button>
          ))}
          {firstDiff && onReviewDiff ? (
            <button
              type="button"
              className="tool-location-link diff-jump-btn"
              onClick={() => onReviewDiff(firstDiff, entry)}
            >
              Review Diff
            </button>
          ) : null}
        </div>
      ) : null}

      {expanded ? (
        <div className="tool-card-body">
          {isCommand ? (
            <CommandBody entry={entry} />
          ) : diffs.length > 0 ? (
            diffs.map((diff, idx) => (
              <DiffBody key={`${diff.path}-${idx}`} diff={diff} entry={entry} onReviewDiff={onReviewDiff} />
            ))
          ) : (
            <GenericBody entry={entry} />
          )}
          {diffs.length > 0 && !isCommand && finalText(entry) ? (
            <div className="tool-section">
              <div className="tool-section-label">Output</div>
              <pre className="tool-pre">{finalText(entry)}</pre>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

/** One tool call, rendered by what it did; re-renders only when its entry changes. */
export const ToolCallCard = memo(ToolCallCardImpl);
