import { useState } from "react";
import type { AgentErrorInfo, SessionConfigOption } from "../types/acp";
import type { SandboxImageClient } from "../types/workspace";
import { SandboxImageBuild } from "./SandboxImageBuild";

interface ErrorCardProps {
  error: AgentErrorInfo;
  configOptions: SessionConfigOption[];
  onRetry?: () => void;
  onNewSession: () => void;
  onChangeConfig: (configId: string, value: string) => void;
  /** Opens the API keys dialog for the session's provider; absent when Studio cannot store keys. */
  onAddKey?: () => void;
  /** Builds a missing bundled sandbox image; absent when the bridge cannot. */
  sandboxImages?: SandboxImageClient;
}

const PICKERS: Record<string, string> = { switch_model: "model", switch_provider: "provider" };

/**
 * A run-ending error: what happened, why, and what to do. Model and provider
 * actions open a picker in place; the run link points at its journal entry.
 */
export function ErrorCard({
  error,
  configOptions,
  onRetry,
  onNewSession,
  onChangeConfig,
  onAddKey,
  sandboxImages,
}: ErrorCardProps) {
  const [picker, setPicker] = useState<string | null>(null);
  const [building, setBuilding] = useState(false);
  const canBuild = Boolean(sandboxImages && error.image);
  const [copied, setCopied] = useState(false);
  const pickerOption = picker ? configOptions.find((opt) => opt.id === picker) : undefined;

  const run = (id: string): void => {
    if (PICKERS[id]) {
      setPicker((open) => (open === PICKERS[id] ? null : PICKERS[id]));
    } else if (id === "retry") {
      onRetry?.();
    } else if (id === "new_session") {
      onNewSession();
    } else if (id === "add_key") {
      onAddKey?.();
    } else if (id === "build_image") {
      setBuilding(true);
    }
  };

  const available = error.actions.filter(
    (a) =>
      (a.id === "retry" && onRetry) ||
      a.id === "new_session" ||
      (a.id === "add_key" && onAddKey) ||
      (a.id === "build_image" && canBuild && !building) ||
      (PICKERS[a.id] && configOptions.some((opt) => opt.id === PICKERS[a.id])),
  );

  const copyPath = async (): Promise<void> => {
    if (!error.journal) return;
    try {
      await navigator.clipboard.writeText(error.journal.path);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  };

  return (
    <section className="error-card" role="alert" aria-label={error.title}>
      <div className="error-card-title">{error.title}</div>
      {error.cause ? <p className="error-card-cause">{error.cause}</p> : null}

      {available.length ? (
        <div className="error-card-actions">
          {available.map((action, idx) => (
            <button
              key={action.id}
              type="button"
              className={idx === 0 ? "btn-primary" : "btn-secondary"}
              aria-expanded={PICKERS[action.id] ? picker === PICKERS[action.id] : undefined}
              onClick={() => run(action.id)}
            >
              {action.label}
            </button>
          ))}
        </div>
      ) : null}

      {canBuild ? (
        <SandboxImageBuild image={error.image!} client={sandboxImages!} onBuilt={onRetry} start={building} />
      ) : null}

      {pickerOption ? (
        <label className="error-card-picker">
          {pickerOption.name} for the next turn
          <select
            value={pickerOption.currentValue}
            onChange={(event) => {
              onChangeConfig(pickerOption.id, event.target.value);
              setPicker(null);
            }}
          >
            {pickerOption.options.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.name}
              </option>
            ))}
          </select>
        </label>
      ) : null}

      {error.detail || error.journal ? (
        <details className="error-card-details">
          <summary>Details</summary>
          {error.detail ? <pre>{error.detail}</pre> : null}
          {error.journal ? (
            <div className="error-card-journal">
              <span className="error-card-run">
                Run <code>{error.runId}</code>, journal entry #{error.journal.seq}
              </span>
              <button type="button" className="btn-secondary" onClick={() => void copyPath()}>
                {copied ? "Copied" : "Copy journal path"}
              </button>
            </div>
          ) : null}
        </details>
      ) : null}
    </section>
  );
}
