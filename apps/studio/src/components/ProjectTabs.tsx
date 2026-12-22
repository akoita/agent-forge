import { Check, CircleAlert, FolderOpen, History, LayoutGrid, LoaderCircle, Plus, X } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import type { ProjectActivity, ProjectHost } from "../state/projects";
import type { ProjectEntry } from "../types/workspace";

interface ProjectTabsProps {
  host: ProjectHost;
  /** Show the folder picker, to open a folder that is not listed. */
  onOpenFolder?: () => void;
}

/** What the project's agents are doing now, in a few words. */
export function agentLine(activity: ProjectActivity | undefined): string {
  if (!activity) return "Idle";
  if (activity.waiting > 0) {
    return activity.waiting === 1 ? "Waiting for your approval" : `${activity.waiting} approvals waiting for you`;
  }
  if (activity.running > 0) {
    return activity.running === 1 ? "Agent working" : `${activity.running} agents working`;
  }
  return "Idle";
}

/** A check's command as people read it, without the `cd <dir> &&` in front. */
export function shortCommand(command: string): string {
  return command.replace(/^\s*cd\s+\S+\s*&&\s*/, "").trim() || command;
}

/** What the project's agent has proven so far: its latest check and the files to review. */
export function proofLine(activity: ProjectActivity | undefined): string {
  const parts: string[] = [];
  const proof = activity?.proof;
  const command = proof ? shortCommand(proof.command) : "";
  if (proof?.status === "passed") parts.push(`${command} passed`);
  else if (proof?.status === "failed") parts.push(`${command} failed`);
  else if (proof?.status === "running") parts.push(`Running ${command}`);
  else parts.push("No check run yet");
  const review = activity?.toReview ?? 0;
  if (review > 0) parts.push(review === 1 ? "1 file to review" : `${review} files to review`);
  return parts.join(" · ");
}

type Signal = "waiting" | "running" | "passed" | "failed" | "idle";

/** The one signal a tab shows: the user is needed, work is under way, or the last check's result. */
export function projectSignal(activity: ProjectActivity | undefined): Signal {
  if (!activity) return "idle";
  if (activity.waiting > 0) return "waiting";
  if (activity.running > 0 || activity.proof?.status === "running") return "running";
  if (activity.proof?.status === "passed") return "passed";
  if (activity.proof?.status === "failed") return "failed";
  return "idle";
}

function SignalMark({ signal }: { signal: Signal }) {
  if (signal === "waiting") return <span className="project-signal is-waiting" aria-hidden="true" />;
  if (signal === "running") return <span className="project-signal is-running" aria-hidden="true" />;
  if (signal === "passed") return <Check className="project-signal-icon is-passed" size={13} aria-hidden="true" />;
  if (signal === "failed") return <CircleAlert className="project-signal-icon is-failed" size={13} aria-hidden="true" />;
  return null;
}

function ProofMark({ activity }: { activity: ProjectActivity | undefined }) {
  const status = activity?.proof?.status;
  if (status === "passed") return <Check className="project-signal-icon is-passed" size={13} aria-hidden="true" />;
  if (status === "failed") return <CircleAlert className="project-signal-icon is-failed" size={13} aria-hidden="true" />;
  if (status === "running") return <LoaderCircle className="project-signal-icon is-running" size={13} aria-hidden="true" />;
  return null;
}

/**
 * Open projects in the top bar. Each tab carries one live signal, and the
 * Projects board shows every project's agent state and its proof: the latest
 * check and the files waiting for review. Picking a project makes it the
 * agents' context; the others keep working in the background.
 */
export function ProjectTabs({ host, onOpenFolder }: ProjectTabsProps) {
  const [boardOpen, setBoardOpen] = useState(false);
  const [error, setError] = useState("");
  const rootRef = useRef<HTMLDivElement>(null);
  const boardId = useId();

  useEffect(() => {
    if (!boardOpen) return undefined;
    const onDown = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setBoardOpen(false);
    };
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [boardOpen]);

  async function run(action: () => Promise<unknown>, closeBoard = true): Promise<void> {
    setError("");
    try {
      await action();
      if (closeBoard) setBoardOpen(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "That did not work.");
    }
  }

  const needsYou = host.projects.filter(
    (p) => p.root !== host.active && (host.activity[p.root]?.waiting ?? 0) > 0,
  ).length;

  function card(project: ProjectEntry) {
    const activity = host.activity[project.root];
    const selected = project.root === host.active;
    const busy = (activity?.running ?? 0) > 0;
    return (
      <li key={project.root} className={`project-card${selected ? " is-active" : ""}`}>
        <button
          type="button"
          className="project-card-main"
          aria-current={selected ? "true" : undefined}
          onClick={() => {
            host.select(project.root);
            setBoardOpen(false);
          }}
        >
          <span className="project-card-head">
            <SignalMark signal={projectSignal(activity)} />
            <span className="project-card-name">{project.name}</span>
            {selected ? <span className="project-card-badge">On screen</span> : null}
          </span>
          <span className="project-card-path">{project.root}</span>
          <span className="project-card-line">
            <span className="project-card-text">
              {agentLine(activity)}
              {activity?.session ? ` · ${activity.session}` : ""}
            </span>
          </span>
          <span className="project-card-line is-proof">
            <ProofMark activity={activity} />
            <span className="project-card-text">{proofLine(activity)}</span>
          </span>
        </button>
        {host.projects.length > 1 ? (
          <button
            type="button"
            className="project-card-close"
            aria-label={`Close ${project.name}`}
            title={busy ? "Its agents are working. Stop them before closing." : `Close ${project.name}`}
            disabled={busy}
            onClick={() => void run(() => host.close(project.root), false)}
          >
            <X size={14} aria-hidden="true" />
          </button>
        ) : null}
      </li>
    );
  }

  return (
    <div className="project-tabs" ref={rootRef}>
      <div className="project-tab-list" role="tablist" aria-label="Open projects">
        {host.projects.map((project) => {
          const activity = host.activity[project.root];
          const selected = project.root === host.active;
          const signal = projectSignal(activity);
          return (
            <button
              key={project.root}
              type="button"
              role="tab"
              aria-selected={selected}
              className={`project-tab${selected ? " is-active" : ""}`}
              title={`${project.root}\n${agentLine(activity)}\n${proofLine(activity)}`}
              onClick={() => host.select(project.root)}
            >
              <SignalMark signal={signal} />
              <span className="project-tab-name">{project.name}</span>
              {signal !== "idle" ? <span className="sr-only">, {agentLine(activity)}</span> : null}
            </button>
          );
        })}
      </div>
      {onOpenFolder ? (
        <button
          type="button"
          className="project-add"
          aria-label="Open Folder"
          title="Open another folder"
          onClick={onOpenFolder}
        >
          <Plus size={15} aria-hidden="true" />
        </button>
      ) : null}
      <div className="project-board-anchor">
        <button
          type="button"
          className={`project-board-button${needsYou > 0 ? " needs-you" : ""}`}
          aria-label={needsYou > 0 ? `Projects, ${needsYou} waiting for you` : "Projects"}
          title="All projects: what each agent is doing and has proven"
          aria-expanded={boardOpen}
          aria-controls={boardOpen ? boardId : undefined}
          onClick={() => setBoardOpen((open) => !open)}
          onKeyDown={(event) => {
            if (event.key === "Escape") setBoardOpen(false);
          }}
        >
          <LayoutGrid size={14} aria-hidden="true" />
          {needsYou > 0 ? <span className="project-board-count">{needsYou}</span> : null}
        </button>
        {boardOpen ? (
          <div
            id={boardId}
            className="project-board"
            role="dialog"
            aria-label="Projects"
            onKeyDown={(event) => {
              if (event.key === "Escape") setBoardOpen(false);
            }}
          >
            <div className="project-board-title">Open projects</div>
            <ul className="project-card-list">{host.projects.map(card)}</ul>
            {host.recent.length > 0 ? (
              <>
                <div className="project-board-title">Recent</div>
                <ul className="project-recent-list">
                  {host.recent.slice(0, 6).map((project) => (
                    <li key={project.root}>
                      <button
                        type="button"
                        className="project-recent"
                        title={project.root}
                        onClick={() => void run(() => host.open(project.root))}
                      >
                        <History size={14} aria-hidden="true" />
                        <span className="project-recent-name">{project.name}</span>
                        <span className="project-recent-path">{project.root}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </>
            ) : null}
            {onOpenFolder ? (
              <button
                type="button"
                className="project-board-open"
                onClick={() => {
                  setBoardOpen(false);
                  onOpenFolder();
                }}
              >
                <FolderOpen size={14} aria-hidden="true" />
                Open another folder…
              </button>
            ) : null}
            {error ? (
              <p className="project-board-error" role="alert">
                {error}
              </p>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
}
