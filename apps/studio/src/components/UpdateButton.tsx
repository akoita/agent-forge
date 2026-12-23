import { ArrowDownToLine, FileText, X } from "lucide-react";
import { useDesktopUpdate, type UpdateState } from "../state/desktopUpdates";

function wording({ phase, version, progress, waitsFor }: UpdateState): { label: string; title: string } {
  switch (phase) {
    case "downloading":
      return { label: `Downloading ${progress}%`, title: `Downloading version ${version}. You can keep working.` };
    case "waiting":
      return waitsFor === "unsaved"
        ? {
            label: "Update waits for unsaved work",
            title: "Save your files, and send or clear the prompts you started in any conversation. Then Studio restarts and updates.",
          }
        : { label: "Update waits for agents", title: "Studio restarts and updates when no agent is running." };
    case "installing":
      return { label: "Installing…", title: `Installing version ${version}. Studio starts again by itself.` };
    default:
      return {
        label: `Update to ${version}`,
        title: `Download version ${version}, then restart Studio when no agent is running`,
      };
  }
}

/** The desktop app's update, in the top bar only while there is one. */
export function UpdateButton() {
  const desktop = useDesktopUpdate();
  if (!desktop || desktop.state.phase === "none") return null;
  const { state, updates } = desktop;
  const { label, title } = wording(state);
  const cancellable = state.phase === "downloading" || state.phase === "waiting";
  return (
    <div className="update-control" role="group" aria-label="Update">
      {state.phase === "available" ? (
        <button type="button" className="update-main" title={title} onClick={() => void updates.update()}>
          <ArrowDownToLine size={14} aria-hidden="true" />
          {label}
        </button>
      ) : (
        <span className="update-main" role="status" title={title}>
          {label}
        </span>
      )}
      {cancellable ? (
        <button type="button" className="update-side" aria-label="Cancel update" title="Cancel the update" onClick={() => void updates.cancel()}>
          <X size={14} aria-hidden="true" />
        </button>
      ) : state.phase === "available" && state.notesUrl ? (
        <a
          className="update-side"
          href={state.notesUrl}
          target="_blank"
          rel="noreferrer"
          aria-label={`What's new in ${state.version}`}
          title={`What's new in ${state.version}`}
        >
          <FileText size={14} aria-hidden="true" />
        </a>
      ) : null}
    </div>
  );
}
