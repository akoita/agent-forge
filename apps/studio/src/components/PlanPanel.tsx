import {
  ArrowDown,
  ArrowUp,
  ChevronDown,
  ChevronRight,
  Circle,
  CircleCheck,
  CircleDashed,
  CircleX,
  ListChecks,
  LoaderCircle,
  MessageSquarePlus,
  Pencil,
  Play,
  Plus,
  Trash2,
  TriangleAlert,
  X,
} from "lucide-react";
import { useId, useState, type KeyboardEvent } from "react";
import type { PlanDocument, PlanStep, PlanStepEdit } from "../types/acp";

export interface PlanPanelProps {
  plan: PlanDocument | null;
  /** The session is in Plan mode: the agent writes the plan and changes no files. */
  planMode: boolean;
  /** A turn is running; comments still go through, edits wait. */
  running: boolean;
  onEdit: (steps: PlanStepEdit[]) => Promise<boolean>;
  onComment: (stepId: string, text: string) => Promise<boolean>;
  onRemoveComment: (stepId: string, commentId: string) => Promise<boolean>;
  /** Leave Plan mode and ask the agent to carry out the plan. */
  onRun: () => void;
}

/** Counts for the header: "2 of 5 done". */
export function planProgress(plan: PlanDocument | null): { done: number; total: number } {
  const steps = plan?.steps ?? [];
  return { done: steps.filter((step) => step.status === "completed").length, total: steps.length };
}

/** A completed step whose check has not passed: the agent said done without proof. */
export function isUnproven(step: PlanStep): boolean {
  return step.status === "completed" && Boolean(step.check) && step.lastCheck?.result !== "met";
}

function StatusIcon({ status }: { status: PlanStep["status"] }) {
  if (status === "completed") return <CircleCheck size={14} className="plan-step-icon is-done" aria-label="Done" />;
  if (status === "in_progress")
    return <LoaderCircle size={14} className="plan-step-icon is-running" aria-label="In progress" />;
  return <Circle size={14} className="plan-step-icon" aria-label="Not started" />;
}

function CheckBadge({ step }: { step: PlanStep }) {
  if (!step.check) return null;
  const result = step.lastCheck?.result;
  const label =
    result === "met" ? "Check passed" : result === "failed" ? "Check failed" : "Check not run yet";
  const Icon = result === "met" ? CircleCheck : result === "failed" ? CircleX : CircleDashed;
  return (
    <div className={`plan-check ${result ? `is-${result}` : ""}`}>
      <Icon size={12} aria-hidden="true" />
      <code title={step.check}>{step.check}</code>
      <span className="plan-check-result">{label}</span>
    </div>
  );
}

interface StepRowProps {
  step: PlanStep;
  index: number;
  onComment: (stepId: string, text: string) => Promise<boolean>;
  onRemoveComment: (stepId: string, commentId: string) => Promise<boolean>;
}

function StepRow({ step, index, onComment, onRemoveComment }: StepRowProps) {
  const [composing, setComposing] = useState(false);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const fieldId = useId();

  const send = async (): Promise<void> => {
    if (!draft.trim() || sending) return;
    setSending(true);
    const ok = await onComment(step.id, draft);
    setSending(false);
    if (ok) {
      setDraft("");
      setComposing(false);
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>): void => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      void send();
    } else if (event.key === "Escape") {
      event.preventDefault();
      setComposing(false);
    }
  };

  return (
    <li className={`plan-step is-${step.status}`} aria-label={`Step ${index + 1}: ${step.title}`}>
      <div className="plan-step-main">
        <StatusIcon status={step.status} />
        <span className="plan-step-number">{index + 1}.</span>
        <span className="plan-step-title">{step.title}</span>
        <button
          type="button"
          className="plan-icon-btn"
          aria-label={`Comment on step ${index + 1}`}
          title="Comment: the agent reads it before this step runs"
          onClick={() => setComposing((open) => !open)}
        >
          <MessageSquarePlus size={14} aria-hidden="true" />
        </button>
      </div>
      <CheckBadge step={step} />
      {isUnproven(step) ? (
        <div className="plan-step-warning" role="note">
          <TriangleAlert size={12} aria-hidden="true" /> Marked done, but its check has not passed.
        </div>
      ) : null}
      {step.comments.length ? (
        <ul className="plan-comments" aria-label={`Comments on step ${index + 1}`}>
          {step.comments.map((comment) => (
            <li key={comment.id} className={`plan-comment ${comment.delivered ? "is-read" : ""}`}>
              <span className="plan-comment-text">{comment.text}</span>
              <span className="plan-comment-state">
                {comment.delivered ? "Read by the agent" : "Waiting for the agent"}
              </span>
              {comment.delivered ? null : (
                <button
                  type="button"
                  className="plan-icon-btn"
                  aria-label="Remove comment"
                  onClick={() => void onRemoveComment(step.id, comment.id)}
                >
                  <X size={12} aria-hidden="true" />
                </button>
              )}
            </li>
          ))}
        </ul>
      ) : null}
      {composing ? (
        <div className="plan-comment-form">
          <label htmlFor={fieldId} className="sr-only">
            Your comment on step {index + 1}
          </label>
          <textarea
            id={fieldId}
            className="plan-comment-input"
            rows={2}
            autoFocus
            value={draft}
            placeholder="Tell the agent how to do this step. Ctrl+Enter sends."
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={onKeyDown}
          />
          <div className="plan-comment-actions">
            <button type="button" className="btn-secondary" onClick={() => setComposing(false)}>
              Cancel
            </button>
            <button type="button" className="btn-primary" disabled={!draft.trim() || sending} onClick={() => void send()}>
              {sending ? "Sending…" : "Comment"}
            </button>
          </div>
        </div>
      ) : null}
    </li>
  );
}

function StepEditor({
  rows,
  setRows,
}: {
  rows: PlanStepEdit[];
  setRows: (rows: PlanStepEdit[]) => void;
}) {
  const update = (at: number, patch: Partial<PlanStepEdit>): void =>
    setRows(rows.map((row, idx) => (idx === at ? { ...row, ...patch } : row)));
  const move = (from: number, to: number): void => {
    if (to < 0 || to >= rows.length) return;
    const next = [...rows];
    const [row] = next.splice(from, 1);
    next.splice(to, 0, row);
    setRows(next);
  };
  return (
    <ol className="plan-steps is-editing" aria-label="Edit plan steps">
      {rows.map((row, idx) => (
        <li key={row.id ?? `new-${idx}`} className="plan-edit-row">
          <span className="plan-step-number">{idx + 1}.</span>
          <div className="plan-edit-fields">
            <input
              className="plan-edit-input"
              aria-label={`Step ${idx + 1} title`}
              value={row.title}
              placeholder="What this step does"
              onChange={(event) => update(idx, { title: event.target.value })}
            />
            <input
              className="plan-edit-input is-mono"
              aria-label={`Step ${idx + 1} check command`}
              value={row.check}
              placeholder="Check command, for example npm test"
              onChange={(event) => update(idx, { check: event.target.value })}
            />
          </div>
          <div className="plan-edit-tools">
            <button type="button" className="plan-icon-btn" aria-label={`Move step ${idx + 1} up`} disabled={idx === 0} onClick={() => move(idx, idx - 1)}>
              <ArrowUp size={14} aria-hidden="true" />
            </button>
            <button
              type="button"
              className="plan-icon-btn"
              aria-label={`Move step ${idx + 1} down`}
              disabled={idx === rows.length - 1}
              onClick={() => move(idx, idx + 1)}
            >
              <ArrowDown size={14} aria-hidden="true" />
            </button>
            <button
              type="button"
              className="plan-icon-btn"
              aria-label={`Delete step ${idx + 1}`}
              onClick={() => setRows(rows.filter((_, at) => at !== idx))}
            >
              <Trash2 size={14} aria-hidden="true" />
            </button>
          </div>
        </li>
      ))}
    </ol>
  );
}

/**
 * The session's plan as a document: the agent writes it, the user edits steps
 * and comments on them, and each step's check shows whether it was proven.
 */
export function PlanPanel({ plan, planMode, running, onEdit, onComment, onRemoveComment, onRun }: PlanPanelProps) {
  const [collapsed, setCollapsed] = useState(false);
  const [rows, setRows] = useState<PlanStepEdit[] | null>(null);
  const [saving, setSaving] = useState(false);
  const steps = plan?.steps ?? [];
  const { done, total } = planProgress(plan);
  const unsent = Boolean(plan && plan.revision > plan.agentRevision && steps.some((s) => s.status !== "completed"));
  const editing = rows !== null;

  const startEdit = (): void => {
    setCollapsed(false);
    setRows(steps.map((step) => ({ id: step.id, title: step.title, check: step.check })));
  };
  const save = async (): Promise<void> => {
    if (!rows) return;
    setSaving(true);
    const ok = await onEdit(rows.filter((row) => row.title.trim()));
    setSaving(false);
    if (ok) setRows(null);
  };

  if (!plan || (total === 0 && !editing)) {
    if (!planMode) return null;
    return (
      <section className="plan-doc is-empty" aria-label="Plan">
        <div className="plan-doc-head">
          <ListChecks size={15} aria-hidden="true" />
          <span className="plan-doc-title">Plan mode</span>
        </div>
        <p className="plan-doc-empty">
          Ask for a change. The agent reads the code and writes a plan here first, without changing files. You can
          edit the steps and comment on them before it starts.
        </p>
      </section>
    );
  }

  return (
    <section className="plan-doc" aria-label="Plan">
      <div className="plan-doc-head">
        <button
          type="button"
          className="plan-icon-btn"
          aria-expanded={!collapsed}
          aria-label={collapsed ? "Show the plan" : "Hide the plan"}
          onClick={() => setCollapsed((value) => !value)}
        >
          {collapsed ? <ChevronRight size={14} aria-hidden="true" /> : <ChevronDown size={14} aria-hidden="true" />}
        </button>
        <ListChecks size={15} aria-hidden="true" />
        <span className="plan-doc-title">Plan</span>
        <span className="plan-doc-count">
          {done} of {total} done
        </span>
        {unsent ? <span className="plan-doc-pill">Your edits go with your next message</span> : null}
        <span className="plan-doc-spacer" />
        {editing ? null : (
          <button
            type="button"
            className="plan-icon-btn"
            aria-label="Edit steps"
            title={running ? "Wait for the turn to end to edit steps" : "Edit steps"}
            disabled={running}
            onClick={startEdit}
          >
            <Pencil size={14} aria-hidden="true" />
          </button>
        )}
      </div>
      {collapsed ? null : editing ? (
        <div className="plan-doc-body">
          <StepEditor rows={rows} setRows={setRows} />
          <div className="plan-doc-actions">
            <button type="button" className="btn-secondary" onClick={() => setRows([...rows, { title: "", check: "" }])}>
              <Plus size={14} aria-hidden="true" /> Add step
            </button>
            <span className="plan-doc-spacer" />
            <button type="button" className="btn-secondary" onClick={() => setRows(null)}>
              Cancel
            </button>
            <button type="button" className="btn-primary" disabled={saving} onClick={() => void save()}>
              {saving ? "Saving…" : "Save plan"}
            </button>
          </div>
        </div>
      ) : (
        <div className="plan-doc-body">
          <ol className="plan-steps">
            {steps.map((step, idx) => (
              <StepRow key={step.id} step={step} index={idx} onComment={onComment} onRemoveComment={onRemoveComment} />
            ))}
          </ol>
          {planMode && done < total ? (
            <div className="plan-doc-actions">
              <span className="plan-doc-hint">The agent leaves Plan mode and follows these steps.</span>
              <span className="plan-doc-spacer" />
              <button type="button" className="btn-primary" disabled={running} onClick={onRun}>
                <Play size={14} aria-hidden="true" /> Carry out the plan
              </button>
            </div>
          ) : null}
        </div>
      )}
    </section>
  );
}
