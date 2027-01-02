import {
  ChevronDown,
  ChevronRight,
  CircleX,
  ClipboardCheck,
  Gauge,
  GitMerge,
  MessageCircleQuestion,
  MessageSquareReply,
  ShieldQuestion,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import type { InboxEntry, IssueReport } from "../types/workspace";
import { IssueReportDialog } from "./IssueReportDialog";

const ICON = 15;

type Decision = "approve" | "reject";

interface Choice {
  label: string;
  /** What the server is told, or "fix" for a fix thread. */
  action: Decision | "fix";
  primary?: boolean;
  /** Status line once it is done. */
  done: string;
}

interface KindLook {
  icon: ReactNode;
  title: string;
  /** "failed" marks evidence of a failure; the rest wait on a decision. */
  tone: "failed" | "waiting";
  choices: Choice[];
}

/** How each kind of item reads, and the answers it offers, in plain words. */
export function kindLook(entry: Pick<InboxEntry, "kind" | "options">): KindLook {
  const retry = entry.options.includes("retry");
  switch (entry.kind) {
    case "input_check":
      return {
        icon: <CircleX size={ICON} />,
        title: "The merged result fails the whole check",
        tone: "failed",
        choices: [
          { label: "Fix in a thread", action: "fix", primary: true, done: "A thread is fixing the check" },
          { label: "Dismiss", action: "reject", done: "Dismissed" },
        ],
      };
    case "review_bundle":
      return {
        icon: <ClipboardCheck size={ICON} />,
        title: "Work is ready to merge",
        tone: "waiting",
        choices: [
          { label: "Merge all", action: "approve", primary: true, done: "Merged into your branch" },
          { label: "Not now", action: "reject", done: "Left for later" },
        ],
      };
    case "conflict":
      return {
        icon: <GitMerge size={ICON} />,
        title: "Two changes touch the same lines",
        tone: "waiting",
        choices: [
          { label: "Try again", action: "approve", primary: true, done: "It will run again" },
          { label: "Drop it", action: "reject", done: "Dropped" },
        ],
      };
    case "budget":
      return {
        icon: <Gauge size={ICON} />,
        title: "This would go over the budget",
        tone: "waiting",
        choices: [
          { label: "Allow it", action: "approve", primary: true, done: "Allowed" },
          { label: "Cancel", action: "reject", done: "Cancelled" },
        ],
      };
    case "clarification":
      return {
        icon: <MessageCircleQuestion size={ICON} />,
        title: "The Super-Agent is unsure what you meant",
        tone: "waiting",
        choices: [
          { label: "Go ahead", action: "approve", primary: true, done: "It will go ahead" },
          { label: "Cancel", action: "reject", done: "Cancelled" },
        ],
      };
    default:
      return {
        icon: <ShieldQuestion size={ICON} />,
        title: retry ? "Its check failed: run it again?" : "Waiting for your approval",
        tone: "waiting",
        choices: [
          { label: retry ? "Run again" : "Approve", action: "approve", primary: true, done: retry ? "It will run again" : "Approved" },
          { label: retry ? "Cancel" : "Reject", action: "reject", done: retry ? "Cancelled" : "Rejected" },
        ],
      };
  }
}

/** Who an item waits on: "for you", the owners by name, or nothing when it is for anyone. */
function OwnerChip({ entry }: { entry: InboxEntry }) {
  const owners = entry.owners ?? [];
  const by = entry.assigned_by ? `Assigned by ${entry.assigned_by}` : undefined;
  if (entry.mine && owners.length > 0) {
    return (
      <span className="needs-you-owner is-mine" title={by}>
        for you
      </span>
    );
  }
  if (owners.length === 0) return null;
  return (
    <span className="needs-you-owner" title={by}>
      for {owners.join(", ")}
    </span>
  );
}

interface NeedsYouProps {
  items: InboxEntry[];
  busy: boolean;
  onAnswer: (itemId: string, decision: Decision, done: string) => void;
  onFix?: (itemId: string) => void;
  /** Set who owns an item; no name gives it back to anyone (#876). */
  onAssign?: (itemId: string, owners: string[]) => void;
  onOpenThread: (threadId: string) => void;
  /** Results you can post on their issues (#843). */
  reports?: IssueReport[];
  onAnswerReport?: (report: IssueReport, post: boolean) => void;
}

/** The result of work that came from an issue, to read before it is posted there. */
function IssueReportItem({
  report,
  busy,
  onRead,
  onSkip,
}: {
  report: IssueReport;
  busy: boolean;
  onRead: () => void;
  onSkip: () => void;
}) {
  const barred = report.can_post ? undefined : "Only the owner of this Studio can post from their GitHub account.";
  return (
    <li className="needs-you-item tone-waiting">
      <div className="needs-you-head">
        <span className="needs-you-icon" aria-hidden="true">
          <MessageSquareReply size={ICON} />
        </span>
        <h3 className="needs-you-title">
          {report.updates ? "Update the result on" : "Post the result on"} issue #{report.number}?
        </h3>
        <span className="needs-you-origin">{report.status}</span>
      </div>
      <p className="needs-you-summary">{report.title}</p>
      <div className="needs-you-actions">
        <button type="button" className="super-btn super-btn-primary" disabled={busy || !report.can_post} title={barred} onClick={onRead}>
          Read the comment
        </button>
        <button type="button" className="super-btn super-btn-quiet" disabled={busy || !report.can_post} title={barred} onClick={onSkip}>
          Don&apos;t post
        </button>
      </div>
    </li>
  );
}

/** A small form that names who an item is for. */
function AssignControl({ entry, busy, onAssign }: { entry: InboxEntry; busy: boolean; onAssign: NonNullable<NeedsYouProps["onAssign"]> }) {
  const [open, setOpen] = useState(false);
  const [names, setNames] = useState("");
  if (!open) {
    return (
      <button
        type="button"
        className="super-btn super-btn-quiet"
        disabled={busy}
        onClick={() => {
          setNames((entry.owners ?? []).join(", "));
          setOpen(true);
        }}
      >
        Assign
      </button>
    );
  }
  return (
    <form
      className="needs-you-assign"
      onSubmit={(event) => {
        event.preventDefault();
        onAssign(entry.item_id, names.split(",").map((name) => name.trim()).filter(Boolean));
        setOpen(false);
      }}
    >
      <input
        aria-label="Who it is for"
        placeholder="Names, separated by commas. Empty: anyone"
        value={names}
        autoFocus
        onChange={(event) => setNames(event.target.value)}
      />
      <button type="submit" className="super-btn super-btn-quiet" disabled={busy}>
        Save
      </button>
      <button type="button" className="super-btn super-btn-quiet" onClick={() => setOpen(false)}>
        Cancel
      </button>
    </form>
  );
}

function NeedsYouItem({ entry, busy, onAnswer, onFix, onAssign, onOpenThread }: Omit<NeedsYouProps, "items" | "reports" | "onAnswerReport"> & { entry: InboxEntry }) {
  const look = kindLook(entry);
  const outside = entry.tickets.length > 0 && entry.tickets.every((t) => !t.thread);
  const barred = entry.can_answer === false;
  return (
    <li className={`needs-you-item tone-${look.tone}`}>
      <div className="needs-you-head">
        <span className="needs-you-icon" aria-hidden="true">
          {look.icon}
        </span>
        <h3 className="needs-you-title">{look.title}</h3>
        {outside ? <span className="needs-you-origin">started outside Studio</span> : null}
        <OwnerChip entry={entry} />
      </div>
      <p className="needs-you-summary">{entry.summary}</p>
      {entry.tickets.length > 0 ? (
        <ul className="needs-you-tickets" aria-label="What it is about">
          {entry.tickets.map((ticket) => (
            <li key={ticket.id}>
              {ticket.thread ? (
                <button
                  type="button"
                  className="needs-you-ticket is-thread"
                  title={`Open the thread: ${ticket.title}`}
                  onClick={() => onOpenThread(ticket.id)}
                >
                  {ticket.title}
                </button>
              ) : (
                <span className="needs-you-ticket" title={ticket.title}>
                  {ticket.title}
                </span>
              )}
            </li>
          ))}
        </ul>
      ) : null}
      {entry.detail.trim() ? (
        <details className="needs-you-detail">
          <summary>Details</summary>
          <pre>{entry.detail}</pre>
        </details>
      ) : null}
      <div className="needs-you-actions">
        {look.choices.map((choice) => (
          <button
            key={choice.label}
            type="button"
            className={`super-btn${choice.primary ? " super-btn-primary" : " super-btn-quiet"}`}
            disabled={busy || barred || (choice.action === "fix" && !onFix)}
            title={barred ? "Your role or your limit does not let you answer this." : undefined}
            onClick={() =>
              choice.action === "fix" ? onFix?.(entry.item_id) : onAnswer(entry.item_id, choice.action, choice.done)
            }
          >
            {choice.label}
          </button>
        ))}
        {onAssign && entry.can_assign !== false && entry.tickets.length > 0 ? <AssignControl entry={entry} busy={busy} onAssign={onAssign} /> : null}
      </div>
    </li>
  );
}

/**
 * The Super-Agent's open questions to you, above the threads: one card per
 * decision, in plain words, with the answers it accepts (#564).
 */
export function NeedsYou({ items, busy, onAnswer, onFix, onAssign, onOpenThread, reports = [], onAnswerReport }: NeedsYouProps) {
  const [collapsed, setCollapsed] = useState(false);
  const [everyone, setEveryone] = useState(false);
  const [reading, setReading] = useState<IssueReport | null>(null);
  const offered = onAnswerReport ? reports : [];
  if (items.length + offered.length === 0 && !reading) return null;
  // The server says whose each item is once you set super_agent.person (#842).
  const knowsYou = items.some((entry) => entry.mine === true || entry.mine === false);
  const mine = items.filter((entry) => entry.mine === true);
  const shown = knowsYou && !everyone ? mine : items;
  return (
    <section className="needs-you" aria-label="Needs you">
      <button type="button" className="needs-you-bar" aria-expanded={!collapsed} onClick={() => setCollapsed((prev) => !prev)}>
        {collapsed ? <ChevronRight size={ICON} /> : <ChevronDown size={ICON} />}
        <span className="needs-you-label">Needs you</span>
        <span className="needs-you-count">{(knowsYou ? mine.length : items.length) + offered.length}</span>
      </button>
      {collapsed ? null : (
        <>
          {knowsYou ? (
            <div className="needs-you-scope" role="group" aria-label="Whose decisions">
              <button type="button" aria-pressed={!everyone} onClick={() => setEveryone(false)}>
                Yours ({mine.length})
              </button>
              <button type="button" aria-pressed={everyone} onClick={() => setEveryone(true)}>
                Team ({items.length})
              </button>
            </div>
          ) : null}
          {shown.length + offered.length === 0 ? (
            <p className="needs-you-empty">Nothing waits on you. Others have {items.length} open.</p>
          ) : (
            <ul className="needs-you-list">
              {shown.map((entry) => (
                <NeedsYouItem
                  key={entry.item_id}
                  entry={entry}
                  busy={busy}
                  onAnswer={onAnswer}
                  onFix={onFix}
                  onAssign={onAssign}
                  onOpenThread={onOpenThread}
                />
              ))}
              {offered.map((report) => (
                <IssueReportItem
                  key={report.input_id}
                  report={report}
                  busy={busy}
                  onRead={() => setReading(report)}
                  onSkip={() => onAnswerReport?.(report, false)}
                />
              ))}
            </ul>
          )}
        </>
      )}
      {reading ? (
        <IssueReportDialog
          report={reading}
          busy={busy}
          onClose={() => setReading(null)}
          onPost={() => {
            onAnswerReport?.(reading, true);
            setReading(null);
          }}
        />
      ) : null}
    </section>
  );
}
