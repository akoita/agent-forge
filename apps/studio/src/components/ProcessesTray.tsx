import { X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { BackgroundProcess, PreviewPort, ProcessLog } from "../types/workspace";

interface ProcessesTrayProps {
  ports: PreviewPort[];
  processes: BackgroundProcess[];
  onClose: () => void;
  onPreview: (port: PreviewPort) => void;
  onStopPort: (port: PreviewPort) => Promise<void>;
  onStopProcess: (process: BackgroundProcess) => Promise<void>;
  loadLog: (process: BackgroundProcess) => Promise<ProcessLog>;
  /** Puts a prompt in the prompt box, from the empty state. */
  onAsk?: (prompt: string) => void;
}

/** Prompt put in the prompt box from the empty state. */
export const START_SERVER_PROMPT = "Start this project's dev server in the background and tell me its port.";

const LOG_REFRESH_MS = 2000;

function formatElapsed(seconds: number): string {
  if (seconds < 60) {
    return `${Math.floor(seconds)}s`;
  }
  if (seconds < 3600) {
    return `${Math.floor(seconds / 60)}m`;
  }
  return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`;
}

function processKey(p: BackgroundProcess): string {
  return `${p.sessionId}:${p.processId}`;
}

/**
 * What the agent left running in its sandbox: servers with their ports, and
 * background commands with their logs. Everything here can be stopped.
 */
export function ProcessesTray({
  ports,
  processes,
  onClose,
  onPreview,
  onStopPort,
  onStopProcess,
  loadLog,
  onAsk,
}: ProcessesTrayProps) {
  const [openLog, setOpenLog] = useState<string | null>(null);
  const [log, setLog] = useState<ProcessLog | null>(null);
  const [logError, setLogError] = useState("");
  const [busy, setBusy] = useState<Set<string>>(new Set());
  const panelRef = useRef<HTMLElement>(null);
  const logRef = useRef<HTMLPreElement>(null);

  useEffect(() => {
    panelRef.current?.focus();
  }, []);

  const logTarget = processes.find((p) => processKey(p) === openLog) ?? null;
  const logTargetRunning = logTarget?.running ?? false;

  // Follow the open log while its command runs.
  useEffect(() => {
    if (!logTarget) {
      setLog(null);
      return;
    }
    let cancelled = false;
    const load = (): void => {
      void loadLog(logTarget)
        .then((next) => {
          if (!cancelled) {
            setLog(next);
            setLogError("");
          }
        })
        .catch((error: unknown) => {
          if (!cancelled) {
            setLogError(error instanceof Error ? error.message : String(error));
          }
        });
    };
    load();
    const timer = logTargetRunning ? setInterval(load, LOG_REFRESH_MS) : undefined;
    return () => {
      cancelled = true;
      if (timer !== undefined) {
        clearInterval(timer);
      }
    };
    // logTarget is derived from openLog; reload only when the selection or its running state changes.
  }, [openLog, logTargetRunning, loadLog]);

  useEffect(() => {
    const el = logRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [log?.text]);

  const run = async (key: string, action: () => Promise<void>): Promise<void> => {
    setBusy((prev) => new Set(prev).add(key));
    try {
      await action();
    } finally {
      setBusy((prev) => {
        const next = new Set(prev);
        next.delete(key);
        return next;
      });
    }
  };

  const running = processes.filter((p) => p.running);
  const finished = processes.filter((p) => !p.running);
  const empty = ports.length === 0 && processes.length === 0;

  return (
    <section
      ref={panelRef}
      className="processes-tray"
      aria-label="Processes"
      tabIndex={-1}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.stopPropagation();
          onClose();
        }
      }}
    >
      <header className="processes-tray-head">
        <strong>Processes</strong>
        <button type="button" className="preview-icon-btn" aria-label="Close processes" onClick={onClose}>
          <X size={14} strokeWidth={2} aria-hidden="true" />
        </button>
      </header>

      {empty ? (
        <div className="processes-empty">
          <p>
            Nothing is running. When the agent starts a dev server or a background command, it shows here with its
            port, a preview, its log and a Stop button.
          </p>
          {onAsk ? (
            <button type="button" className="tray-btn" onClick={() => onAsk(START_SERVER_PROMPT)}>
              Ask the agent to start the dev server
            </button>
          ) : null}
        </div>
      ) : null}

      {ports.length > 0 ? (
        <>
          <h4 className="processes-section">Servers</h4>
          <ul className="processes-list" aria-label="Servers">
            {ports.map((p) => {
              const key = `port:${p.sessionId}:${p.port}`;
              return (
                <li key={key} className="processes-row">
                  <span className="port-dot" aria-hidden="true" />
                  <span className="processes-main">Port {p.port}</span>
                  <button type="button" className="tray-btn" onClick={() => onPreview(p)}>
                    Preview
                  </button>
                  <button
                    type="button"
                    className="tray-btn danger"
                    disabled={busy.has(key)}
                    aria-label={`Stop the server on port ${p.port}`}
                    onClick={() => void run(key, () => onStopPort(p))}
                  >
                    {busy.has(key) ? "Stopping…" : "Stop"}
                  </button>
                </li>
              );
            })}
          </ul>
        </>
      ) : null}

      {processes.length > 0 ? (
        <>
          <h4 className="processes-section">Background commands</h4>
          <ul className="processes-list" aria-label="Background commands">
            {[...running, ...finished].map((p) => {
              const key = processKey(p);
              const logOpen = openLog === key;
              return (
                <li key={key} className={`processes-row${p.running ? "" : " finished"}`}>
                  <span
                    className={`process-state ${p.running ? "running" : "exited"}`}
                    aria-label={p.running ? "Running" : `Exited ${p.exitCode ?? ""}`.trim()}
                    title={p.running ? "Running" : `Exited with code ${p.exitCode ?? "?"}`}
                  />
                  <code className="processes-main" title={p.command}>
                    {p.command}
                  </code>
                  <span className="processes-meta">
                    {p.running ? formatElapsed(p.elapsedSeconds) : `exit ${p.exitCode ?? "?"}`}
                  </span>
                  <button
                    type="button"
                    className="tray-btn"
                    aria-expanded={logOpen}
                    aria-label={`${logOpen ? "Hide" : "Show"} logs of ${p.command}`}
                    onClick={() => setOpenLog(logOpen ? null : key)}
                  >
                    Logs
                  </button>
                  {p.running ? (
                    <button
                      type="button"
                      className="tray-btn danger"
                      disabled={busy.has(key)}
                      aria-label={`Stop ${p.command}`}
                      onClick={() => void run(key, () => onStopProcess(p))}
                    >
                      {busy.has(key) ? "Stopping…" : "Stop"}
                    </button>
                  ) : null}
                  {logOpen ? (
                    <div className="processes-log-wrap">
                      {logError ? (
                        <p className="processes-log-error" role="alert">
                          {logError}
                        </p>
                      ) : (
                        <pre ref={logRef} className="processes-log" aria-label={`Logs of ${p.command}`}>
                          {log?.truncated ? "… earlier output omitted\n" : ""}
                          {log ? log.text || "(no output yet)" : "Loading…"}
                        </pre>
                      )}
                    </div>
                  ) : null}
                </li>
              );
            })}
          </ul>
        </>
      ) : null}
    </section>
  );
}
