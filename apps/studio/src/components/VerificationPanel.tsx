import { useEffect, useRef, useState } from "react";
import type { RerunResult } from "../types/workspace";
import { formatDuration } from "../utils/toolSummary";
import {
  findFailingTests,
  findFailureLocations,
  fixPrompt,
  type VerificationRun,
} from "../utils/verification";

interface VerificationPanelProps {
  /** The latest turn's check, or null when the turn ran no command. */
  run: VerificationRun | null;
  onClose: () => void;
  onOpenLocation: (path: string, line: number | null) => void;
  /** Runs the command again in the agent's sandbox. Absent when it cannot. */
  onRerun?: (command: string) => Promise<RerunResult>;
  onAskFix: (prompt: string) => void;
}

/** Prompt put in the prompt box from the empty state. */
export const RUN_CHECKS_PROMPT = "Run the tests and summarize any failures with their likely cause.";

function statusOf(run: VerificationRun): { label: string; tone: string } {
  if (run.running) return { label: "running", tone: "running" };
  if (run.exitCode === 0) return { label: "passed", tone: "passed" };
  if (run.exitCode === null) return { label: "no result", tone: "idle" };
  return { label: `failed (exit ${run.exitCode})`, tone: "failed" };
}

/**
 * What the latest check ran and printed: the command, its failing tests and
 * file locations, and the full log. Rerun it in the agent's sandbox, or ask
 * the agent to fix it with the failure as context.
 */
export function VerificationPanel({ run, onClose, onOpenLocation, onRerun, onAskFix }: VerificationPanelProps) {
  const panelRef = useRef<HTMLElement>(null);
  const [rerun, setRerun] = useState<VerificationRun | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    panelRef.current?.focus();
  }, []);

  // A new turn replaces any earlier rerun.
  useEffect(() => {
    setRerun(null);
    setError("");
  }, [run?.command, run?.output]);

  const shown = rerun ?? run;

  const doRerun = async (): Promise<void> => {
    if (!shown || !onRerun) return;
    setBusy(true);
    setError("");
    try {
      const result = await onRerun(shown.command);
      setRerun({
        command: result.command,
        output: result.output,
        exitCode: result.exitCode,
        durationMs: result.durationMs,
        running: false,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Rerun failed.");
    } finally {
      setBusy(false);
    }
  };

  const status = shown ? (busy ? { label: "running", tone: "running" } : statusOf(shown)) : null;
  const failing = shown ? findFailingTests(shown.output) : [];
  const locations = shown ? findFailureLocations(shown.output) : [];
  const failed = !!shown && !shown.running && shown.exitCode !== null && shown.exitCode !== 0;

  return (
    <section
      ref={panelRef}
      className="processes-tray verification-panel"
      aria-label="Verification"
      tabIndex={-1}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.stopPropagation();
          onClose();
        }
      }}
    >
      <header className="processes-tray-head">
        <strong>Verification</strong>
        <button type="button" className="preview-icon-btn" aria-label="Close verification" onClick={onClose}>
          ×
        </button>
      </header>

      {!shown || !status ? (
        <div className="processes-empty">
          <p>
            No check has run yet. When the agent runs tests, a linter or a build, this shows the command, whether it
            passed, and the failing tests with links to their lines.
          </p>
          <button type="button" className="tray-btn" onClick={() => onAskFix(RUN_CHECKS_PROMPT)}>
            Ask the agent to run the tests
          </button>
        </div>
      ) : (
        <>
          <div className="verification-head">
            <code className="verification-command">$ {shown.command}</code>
            <span className={`verification-status verification-${status.tone}`} role="status">
              {status.label}
              {shown.durationMs !== null && !busy ? ` · ${formatDuration(shown.durationMs)}` : ""}
            </span>
          </div>

          <div className="verification-actions">
            {onRerun ? (
              <button type="button" className="tray-btn" disabled={busy || shown.running} onClick={() => void doRerun()}>
                {busy ? "Running…" : "Rerun"}
              </button>
            ) : null}
            {failed ? (
              <button type="button" className="tray-btn" onClick={() => onAskFix(fixPrompt(shown))}>
                Ask agent to fix
              </button>
            ) : null}
            {rerun ? <span className="processes-meta">Rerun by you, not seen by the agent</span> : null}
          </div>
          {error ? (
            <p className="verification-error" role="alert">
              {error}
            </p>
          ) : null}

          {failing.length ? (
            <>
              <div className="processes-section">Failing tests</div>
              <ul className="processes-list verification-tests">
                {failing.map((name) => (
                  <li key={name} className="processes-row">
                    <code className="processes-main">{name}</code>
                  </li>
                ))}
              </ul>
            </>
          ) : null}

          {locations.length ? (
            <>
              <div className="processes-section">Locations</div>
              <ul className="processes-list" aria-label="Failure locations">
                {locations.map((loc) => (
                  <li key={`${loc.path}:${loc.line}`} className="processes-row">
                    <button
                      type="button"
                      className="verification-location"
                      title={loc.text}
                      onClick={() => onOpenLocation(loc.path, loc.line)}
                    >
                      {loc.path}:{loc.line}
                    </button>
                  </li>
                ))}
              </ul>
            </>
          ) : null}

          <div className="processes-section">Log</div>
          <pre className="verification-log" aria-label={`Output of ${shown.command}`}>
            {shown.output || "(no output)"}
          </pre>
        </>
      )}
    </section>
  );
}
