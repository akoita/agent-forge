import type { ModelHealth, SessionConfigOption } from "../types/acp";
import { ErrorCard } from "./ErrorCard";

interface ModelHealthNoticeProps {
  health: ModelHealth;
  configOptions: SessionConfigOption[];
  onChangeConfig: (configId: string, value: string) => void;
  onRecheck: () => void;
  onNewSession: () => void;
  onDryRun?: () => void;
  /** Opens the API keys dialog; offered on key errors. */
  onAddKey?: () => void;
}

/**
 * Says whether the session's model answers before the first prompt: a status
 * line while checking or when ready, the error card with fixes when not.
 */
export function ModelHealthNotice({
  health,
  configOptions,
  onChangeConfig,
  onRecheck,
  onNewSession,
  onDryRun,
  onAddKey,
}: ModelHealthNoticeProps) {
  if (health.status === "unknown") {
    return null;
  }
  if (health.status === "error") {
    return (
      <div className="model-health-error">
        <ErrorCard
          error={{ ...health.error, actions: [...health.error.actions.filter((a) => a.id !== "retry"), { id: "retry", label: "Check again" }] }}
          configOptions={configOptions}
          onRetry={onRecheck}
          onNewSession={onNewSession}
          onChangeConfig={onChangeConfig}
          onAddKey={onAddKey}
        />
        {onDryRun ? (
          <p className="model-health-dry">
            No key at hand?{" "}
            <button type="button" className="link-button" onClick={onDryRun}>
              Try a dry run
            </button>{" "}
            to see a full turn on a scripted model.
          </p>
        ) : null}
      </div>
    );
  }
  return (
    <p className={`model-health model-health-${health.status}`} role="status">
      <span className="health-dot" aria-hidden="true" />
      {health.status === "checking" ? `Checking ${health.model}…` : `${health.model} is ready.`}
    </p>
  );
}

/** Short text for the model chip's tooltip and badge. */
export function healthLabel(health: ModelHealth): string {
  switch (health.status) {
    case "checking":
      return "Checking the model";
    case "ok":
      return "The model answered";
    case "error":
      return health.error.title;
    default:
      return "";
  }
}
