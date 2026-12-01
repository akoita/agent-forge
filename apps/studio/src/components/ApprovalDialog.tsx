import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { ALLOW_PATTERN_OPTION, type PermissionOption, type PermissionRequest } from "../types/acp";

interface ApprovalDialogProps {
  request: PermissionRequest;
  /** How many approvals wait, this one included. */
  queueLength?: number;
  onRespond: (requestId: number, optionId: string, pattern?: string) => void;
}

function formatInputPreview(rawInput: unknown): string {
  if (rawInput === undefined || rawInput === null) {
    return "";
  }
  if (typeof rawInput === "string") {
    return rawInput;
  }
  try {
    return JSON.stringify(rawInput, null, 2);
  } catch {
    return String(rawInput);
  }
}

function field(rawInput: unknown, key: string): unknown {
  return rawInput && typeof rawInput === "object" ? (rawInput as Record<string, unknown>)[key] : undefined;
}

/** What the tool is about to do, as a command, a list of file changes, or JSON. */
function ActionPreview({ request }: { request: PermissionRequest }) {
  const { rawInput, title } = request.toolCall;
  const command = field(rawInput, "command");
  if (typeof command === "string" && command.trim()) {
    return <pre className="approval-input approval-command">{`$ ${command}`}</pre>;
  }
  const operations = field(rawInput, "operations");
  if (title === "apply_patch" && Array.isArray(operations)) {
    return (
      <ul className="approval-ops">
        {operations.map((op, idx) => {
          const action = String(field(op, "action") ?? "change");
          return (
            <li key={idx} className={`approval-op op-${action}`}>
              <span className="approval-op-action">{action}</span> <code>{String(field(op, "path") ?? "?")}</code>
            </li>
          );
        })}
      </ul>
    );
  }
  const preview = formatInputPreview(rawInput);
  return preview ? <pre className="approval-input">{preview}</pre> : null;
}

const KEY_HINTS: Record<string, string> = {
  allow_once: "Y",
  allow_always: "A",
  [ALLOW_PATTERN_OPTION]: "P",
  reject_once: "N",
  reject_always: "N",
};

function keyFor(option: PermissionOption): string {
  return KEY_HINTS[option.optionId] ?? KEY_HINTS[option.kind] ?? "";
}

/**
 * An approval request, shown inline at the end of the timeline where the
 * agent stopped. It says which policy rule asked, and answers by keyboard:
 * Y or Enter allows once, A always allows the category, P allows commands
 * like this one (with an editable pattern), N or Esc rejects.
 */
export function ApprovalDialog({ request, queueLength = 1, onRespond }: ApprovalDialogProps) {
  const cardRef = useRef<HTMLDivElement>(null);
  const patternRef = useRef<HTMLInputElement>(null);
  const policy = request.policy;
  const [editing, setEditing] = useState(false);
  const [pattern, setPattern] = useState(policy?.suggestedPattern ?? "");

  useEffect(() => {
    setEditing(false);
    setPattern(request.policy?.suggestedPattern ?? "");
    cardRef.current?.focus();
    cardRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [request.requestId, request.policy?.suggestedPattern]);

  useEffect(() => {
    if (editing) {
      patternRef.current?.focus();
      patternRef.current?.select();
    }
  }, [editing]);

  const find = (pred: (o: PermissionOption) => boolean): PermissionOption | undefined =>
    request.options.find(pred);
  const allowOnce = find((o) => o.kind === "allow_once");
  const reject = find((o) => o.kind === "reject_once") ?? find((o) => o.kind === "reject_always");
  const patternOption = policy?.suggestedPattern !== undefined
    ? find((o) => o.optionId === ALLOW_PATTERN_OPTION)
    : undefined;
  const allowAlways = find((o) => o.kind === "allow_always" && o.optionId !== ALLOW_PATTERN_OPTION);

  const choose = (option: PermissionOption | undefined): void => {
    if (!option) {
      return;
    }
    if (option.optionId === ALLOW_PATTERN_OPTION) {
      setEditing(true);
      return;
    }
    onRespond(request.requestId, option.optionId);
  };

  const confirmPattern = (): void => {
    const glob = pattern.trim();
    if (patternOption && glob) {
      onRespond(request.requestId, patternOption.optionId, glob);
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>): void => {
    if (editing || event.target !== cardRef.current || event.metaKey || event.ctrlKey || event.altKey) {
      return;
    }
    const key = event.key.toLowerCase();
    const target =
      key === "enter" || key === "y"
        ? allowOnce
        : key === "a"
          ? allowAlways
          : key === "p"
            ? patternOption
            : key === "n" || key === "escape"
              ? reject
              : undefined;
    if (target) {
      event.preventDefault();
      event.stopPropagation();
      choose(target);
    }
  };

  return (
    <div
      ref={cardRef}
      className="approval-dialog"
      role="dialog"
      aria-label="Tool permission request"
      aria-describedby={`approval-why-${request.requestId}`}
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      <div className="approval-header">
        <span className="approval-badge">Approval needed</span>
        <span className="approval-tool">{request.toolCall.title}</span>
        {queueLength > 1 ? (
          <span className="approval-queue" aria-label={`1 of ${queueLength} approvals`}>
            1 of {queueLength}
          </span>
        ) : null}
      </div>

      <ActionPreview request={request} />

      <div className="approval-why" id={`approval-why-${request.requestId}`}>
        {policy ? (
          <>
            <div>{policy.reason}</div>
            <div className="approval-rule">
              <span className="approval-rule-label">Rule</span> <code>{policy.rule || policy.category}</code>
              {policy.mode ? <span className="approval-rule-mode"> · approval mode {policy.mode}</span> : null}
            </div>
          </>
        ) : (
          <div>The agent asks before running {request.toolCall.title}.</div>
        )}
      </div>

      {editing && patternOption ? (
        <form
          className="approval-pattern"
          onSubmit={(event) => {
            event.preventDefault();
            confirmPattern();
          }}
        >
          <label htmlFor={`approval-pattern-${request.requestId}`}>
            Allow commands matching (<code>*</code> matches anything; commands with <code>;</code>,{" "}
            <code>|</code>, <code>&amp;</code>, <code>$(</code> or redirects always ask)
          </label>
          <div className="approval-pattern-row">
            <input
              id={`approval-pattern-${request.requestId}`}
              ref={patternRef}
              value={pattern}
              spellCheck={false}
              onChange={(event) => setPattern(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  event.preventDefault();
                  event.stopPropagation();
                  setEditing(false);
                  cardRef.current?.focus();
                }
              }}
            />
            <button type="submit" className="btn-primary" disabled={!pattern.trim()}>
              Allow pattern
            </button>
          </div>
        </form>
      ) : null}

      <div className="approval-actions">
        {request.options
          .filter((opt) => opt.optionId !== ALLOW_PATTERN_OPTION || patternOption)
          .map((opt) => {
            const isReject = opt.kind.startsWith("reject");
            const isOnce = opt.kind === "allow_once";
            const btnClass = isReject ? "btn-danger" : isOnce ? "btn-primary" : "btn-secondary";
            const key = keyFor(opt);
            return (
              <button
                key={opt.optionId}
                type="button"
                className={btnClass}
                aria-label={opt.name}
                aria-keyshortcuts={key || undefined}
                onClick={() => choose(opt)}
              >
                {opt.name}
                {key ? <kbd className="approval-key">{key}</kbd> : null}
              </button>
            );
          })}
      </div>
    </div>
  );
}
