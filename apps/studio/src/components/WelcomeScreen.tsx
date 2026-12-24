import { Check, Loader2, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import type { ModelHealth } from "../types/acp";
import { formatChord } from "../utils/actions";

interface WelcomeScreenProps {
  connected: boolean;
  connecting: boolean;
  workspaceRoot: string;
  modelHealth: ModelHealth;
  /** Opens the folder picker; absent when the bridge cannot switch folders. */
  onOpenFolder?: () => void;
  /** Starts a conversation that needs no folder. */
  onStartScratch?: () => void;
  /** Runs one turn on the keyless scripted model. */
  onDryRun?: () => void;
  /** Puts the cursor in the agent's prompt box. */
  onFocusPrompt?: () => void;
}

type StepState = "done" | "current" | "todo" | "failed";

interface StepProps {
  index: number;
  state: StepState;
  title: string;
  /** Short status on the right of the step, such as "Done" or a key cap. */
  meta?: ReactNode;
  /** Show a spinner in the mark while the step is working. */
  working?: boolean;
  children?: ReactNode;
}

function StepMark({ index, state, working }: Pick<StepProps, "index" | "state" | "working">) {
  if (state === "done") return <Check size={14} aria-hidden="true" />;
  if (state === "failed") return <TriangleAlert size={14} aria-hidden="true" />;
  if (working) return <Loader2 size={14} aria-hidden="true" className="welcome-spin" />;
  return <span aria-hidden="true">{index}</span>;
}

function Step({ index, state, title, meta, working, children }: StepProps) {
  return (
    <li className={`welcome-step welcome-step-${state}`} aria-current={state === "current" ? "step" : undefined}>
      <span className="welcome-step-mark">
        <StepMark index={index} state={state} working={working} />
      </span>
      <div className="welcome-step-body">
        <div className="welcome-step-head">
          <div className="welcome-step-title">{title}</div>
          {meta ? <div className="welcome-step-meta">{meta}</div> : null}
        </div>
        {children ? <div className="welcome-step-detail">{children}</div> : null}
      </div>
    </li>
  );
}

/**
 * The editor area before a file is open: where the user is in getting
 * started, and the one thing to do next.
 */
export function WelcomeScreen({
  connected,
  connecting,
  workspaceRoot,
  modelHealth,
  onOpenFolder,
  onStartScratch,
  onDryRun,
  onFocusPrompt,
}: WelcomeScreenProps) {
  const hasFolder = connected && Boolean(workspaceRoot);
  const connectState: StepState = connected ? "done" : "current";
  const folderState: StepState = hasFolder ? "done" : connected ? "current" : "todo";
  const modelState: StepState = !hasFolder
    ? "todo"
    : modelHealth.status === "ok"
      ? "done"
      : modelHealth.status === "error"
        ? "failed"
        : "current";
  const askState: StepState = hasFolder && modelHealth.status === "ok" ? "current" : "todo";

  return (
    <section className="welcome-screen" aria-labelledby="welcome-title">
      <h1 id="welcome-title">Welcome to Agent Forge Studio</h1>
      <p className="welcome-lead">
        Ask a coding agent to change, run or explain code in a folder. Every step it takes shows
        up in the agent panel, and commands that change things wait for your approval.
      </p>
      <ol className="welcome-steps">
        <Step
          index={1}
          state={connectState}
          title={connected ? "Connected to Agent Forge" : "Connect to Agent Forge"}
          meta={connected ? "Done" : null}
          working={connecting}
        >
          {connected ? null : connecting ? (
            "Connecting…"
          ) : (
            <>
              Open the link that <code>agent-forge studio</code> printed, or paste its token in the
              bar above and press Connect. This browser then stays signed in when Studio restarts.
            </>
          )}
        </Step>
        <Step
          index={2}
          state={folderState}
          title={hasFolder ? "Folder open" : "Open a folder"}
          meta={hasFolder ? "Done" : null}
        >
          {hasFolder ? (
            <code className="welcome-path">{workspaceRoot}</code>
          ) : connected && onOpenFolder ? (
            <div className="welcome-actions">
              <button type="button" className="btn-primary" onClick={onOpenFolder}>
                Open folder
              </button>
              {onStartScratch ? (
                <button type="button" className="btn-secondary" onClick={onStartScratch}>
                  Start without a project
                </button>
              ) : null}
            </div>
          ) : (
            "The agent works only inside the folder you pick."
          )}
        </Step>
        <Step
          index={3}
          state={modelState}
          meta={modelHealth.status === "ok" ? "Done" : modelHealth.status === "checking" ? "Checking…" : null}
          working={modelHealth.status === "checking"}
          title={
            modelHealth.status === "ok"
              ? `${modelHealth.model} is ready`
              : modelHealth.status === "error"
                ? modelHealth.error.title
                : "Check the model"
          }
        >
          {modelHealth.status === "checking" ? (
            `Checking ${modelHealth.model} with a one-line request…`
          ) : modelHealth.status === "error" ? (
            <>
              {modelHealth.error.cause} The agent panel has the fixes.
              {onDryRun ? (
                <div className="welcome-actions">
                  <button type="button" className="btn-secondary" onClick={onDryRun}>
                    Try a dry run without a key
                  </button>
                </div>
              ) : null}
            </>
          ) : modelHealth.status === "unknown" && hasFolder ? (
            "This agent does not report model health."
          ) : null}
        </Step>
        <Step
          index={4}
          state={askState}
          title="Ask the agent"
          meta={<kbd>{formatChord({ mod: true, key: "l" })}</kbd>}
        >
          {hasFolder ? (
            <div className="welcome-actions">
              {onFocusPrompt ? (
                <button type="button" className="btn-primary" onClick={onFocusPrompt}>
                  Write a task
                </button>
              ) : null}
              {onDryRun ? (
                <button type="button" className="btn-secondary" onClick={onDryRun}>
                  Try a dry run
                </button>
              ) : null}
            </div>
          ) : (
            "Describe a change, a bug or a question in the agent panel."
          )}
        </Step>
      </ol>
      <p className="welcome-foot">
        A dry run uses a scripted model: it lists the folder, reads a file and runs one command, with
        no key and no cost. Press <kbd>Ctrl</kbd>+<kbd>P</kbd> to open a file.
      </p>
    </section>
  );
}
