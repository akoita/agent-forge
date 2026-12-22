import { useState } from "react";
import type { EditorDiagnostic, PreviewPort, VerificationSummary } from "../types/workspace";

interface DiagnosticsBarProps {
  activePath: string | null;
  language: string;
  dirty: boolean;
  diagnostics: EditorDiagnostic[];
  statusMessage: string;
  verification?: VerificationSummary;
  onSelectDiagnostic: (diag: EditorDiagnostic) => void;
  /** Servers the agent started in its sandbox. */
  previewPorts?: PreviewPort[];
  onOpenPreview?: (port: PreviewPort) => void;
  runningProcesses?: number;
  processesOpen?: boolean;
  onToggleProcesses?: () => void;
  /** Opens the verification panel from the Verify pill. */
  onOpenVerification?: () => void;
  verificationOpen?: boolean;
}

export function DiagnosticsBar({
  activePath,
  language,
  dirty,
  diagnostics,
  statusMessage,
  verification,
  onSelectDiagnostic,
  previewPorts = [],
  runningProcesses = 0,
  processesOpen = false,
  onToggleProcesses,
  onOpenPreview,
  onOpenVerification,
  verificationOpen = false,
}: DiagnosticsBarProps) {
  const [expanded, setExpanded] = useState(false);
  const errors = diagnostics.filter((d) => d.severity === "error").length;
  // Before the first check there is no result to show.
  const checked = verification && (verification.status !== "idle" || verificationOpen);
  const warnings = diagnostics.filter((d) => d.severity === "warning").length;

  const lasting =
    diagnostics.length > 0 ||
    Boolean(checked) ||
    (Boolean(onOpenPreview) && previewPorts.length > 0) ||
    Boolean(onToggleProcesses) ||
    Boolean(activePath);
  if (!lasting && !statusMessage) return null;

  return (
    // A passing note floats, so the page does not move when it comes and goes.
    <footer className={`studio-footer${lasting ? "" : " is-note"}`}>
      {expanded && diagnostics.length > 0 ? (
        <div className="diagnostics-drawer" role="region" aria-label="Problems">
          {diagnostics.map((diag, idx) => (
            <button
              key={`${diag.path}-${diag.line}-${idx}`}
              type="button"
              className={`diagnostic-row diagnostic-${diag.severity}`}
              onClick={() => onSelectDiagnostic(diag)}
            >
              <span className="diagnostic-sev">{diag.severity.toUpperCase()}</span>
              <span className="diagnostic-loc">
                {diag.path}:{diag.line}
              </span>
              <span className="diagnostic-msg">{diag.message}</span>
            </button>
          ))}
        </div>
      ) : null}

      <div className="statusbar">
        <div className="statusbar-left">
          {diagnostics.length > 0 ? (
            <button
              type="button"
              className="statusbar-btn statusbar-problems"
              onClick={() => setExpanded((prev) => !prev)}
              aria-expanded={expanded}
              title="Show the problems in open files"
            >
              {errors > 0 ? <span>Errors: {errors}</span> : null}
              {warnings > 0 ? <span>Warnings: {warnings}</span> : null}
              {errors + warnings === 0 ? <span>Notes: {diagnostics.length}</span> : null}
            </button>
          ) : null}
          {checked && onOpenVerification ? (
            <button
              type="button"
              className={`verification-pill verification-${verification.status}`}
              title={`${verification.detail}. Open the verification log`}
              aria-expanded={verificationOpen}
              onClick={onOpenVerification}
            >
              Verify: {verification.status}
            </button>
          ) : checked ? (
            <span
              className={`verification-pill verification-${verification.status}`}
              title={verification.detail}
            >
              Verify: {verification.status}
            </span>
          ) : null}
          {onOpenPreview && previewPorts.length > 0 ? (
            <span className="ports-tray" role="group" aria-label="Agent servers">
              <span className="ports-tray-label">Ports</span>
              {previewPorts.map((p) => (
                <button
                  key={`${p.sessionId}:${p.port}`}
                  type="button"
                  className={`port-chip${p.url ? " port-chip-forwarded" : ""}`}
                  title={`Preview the server on sandbox port ${p.port}`}
                  onClick={() => onOpenPreview(p)}
                >
                  <span className="port-dot" aria-hidden="true" />
                  {p.port}
                </button>
              ))}
            </span>
          ) : null}
          {onToggleProcesses ? (
            <button
              type="button"
              className={`statusbar-btn${processesOpen ? " active" : ""}`}
              aria-expanded={processesOpen}
              title="Servers and background commands the agent started"
              onClick={onToggleProcesses}
            >
              Processes{runningProcesses > 0 ? ` ${runningProcesses}` : ""}
            </button>
          ) : null}
          {statusMessage ? <span className="statusbar-note">{statusMessage}</span> : null}
        </div>
        <div className="statusbar-right">
          {activePath ? (
            <>
              <span>{activePath}</span>
              <span>{language}</span>
              <span>{dirty ? "Modified" : "Saved"}</span>
            </>
          ) : null}
        </div>
      </div>
    </footer>
  );
}
