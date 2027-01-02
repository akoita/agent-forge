import { TriangleAlert } from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { ALLOW_PATTERN_OPTION, type PermissionOption, type PermissionRequest } from "../types/acp";
import { heldContent } from "../utils/receipt";
import { visibleText } from "../utils/visibleText";
import { HeldContent } from "./HeldContent";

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
    return visibleText(rawInput);
  }
  try {
    return visibleText(JSON.stringify(rawInput, null, 2));
  } catch {
    return visibleText(String(rawInput));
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
    return <pre className="approval-input approval-command">{`$ ${visibleText(command)}`}</pre>;
  }
  const operations = field(rawInput, "operations");
  if (title === "apply_patch" && Array.isArray(operations)) {
    return (
      <ul className="approval-ops">
        {operations.map((op, idx) => {
          const action = String(field(op, "action") ?? "change");
          return (
            <li key={idx} className={`approval-op op-${action}`}>
              <span className="approval-op-action">{action}</span> <code>{visibleText(String(field(op, "path") ?? "?"))}</code>
            </li>
          );
        })}
      </ul>
    );
  }
  const preview = formatInputPreview(rawInput);
  return preview ? <pre className="approval-input">{preview}</pre> : null;
}

const NETWORK_TOOL = "request_sandbox_permission";

const NETWORK_TITLES: Record<string, string> = {
  registries: "Allow package downloads?",
  allowlist: "Allow access to these hosts?",
  open: "Allow access to any public host?",
  off: "Turn the network off?",
};

/** Plain-language summary of a network request, instead of raw JSON. */
function NetworkRequestBody({ request }: { request: PermissionRequest }) {
  const { rawInput } = request.toolCall;
  const mode = String(field(rawInput, "mode") ?? "");
  const reason = visibleText(String(field(rawInput, "reason") ?? "").trim());
  const rawHosts = field(rawInput, "hosts");
  const hosts = Array.isArray(rawHosts) ? rawHosts.map((host) => visibleText(String(host))) : [];
  const facts: Record<string, string> = {
    registries: "Package registries only, such as pypi.org or registry.npmjs.org. Other hosts stay blocked.",
    allowlist: `${hosts.join(", ")}, plus package registries. Other hosts stay blocked.`,
    open: "Any public host. Your local network and cloud metadata stay blocked.",
    off: "The sandbox goes back to no network.",
  };
  return (
    <div className="approval-network">
      <div className="approval-network-title">{NETWORK_TITLES[mode] ?? `Change the network to ${mode}?`}</div>
      {reason ? <p className="approval-network-reason">{reason}</p> : null}
      <p className={`approval-network-facts${mode === "open" ? " is-wide" : ""}`}>
        {facts[mode] ?? ""} You can turn it off at any time.
      </p>
    </div>
  );
}

/** `connection_change` in `agent/approvals.py`: something is sent to a service the user connected. */
const CONNECTION_CATEGORY = "connection_change";

/** One argument as a shell would need it, so that two arguments never look like one. */
function quoted(word: string): string {
  return /^[\w@%+=:,./-]+$/.test(word) ? word : `'${word.replaceAll("'", `'"'"'`)}'`;
}

function asText(value: unknown): string {
  if (typeof value === "string") return visibleText(value);
  const words = Array.isArray(value) && value.length > 0 && value.every((item) => typeof item === "string");
  return visibleText(words ? value.map(quoted).join(" ") : JSON.stringify(value, null, 2));
}

/** *text* with each private detail marked, so that it stands out in a long body. */
function Marked({ text, details }: { text: string; details: string[] }) {
  if (details.length === 0) return <>{text}</>;
  const escaped = details.map((item) => item.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  // A split with one group puts the matches at the odd places.
  const parts = text.split(new RegExp(`(${escaped.join("|")})`, "i"));
  return <>{parts.map((part, idx) => (idx % 2 === 1 ? <mark key={idx}>{part}</mark> : part))}</>;
}

/** Everything that would be sent to a connected service, as text to read. */
function ConnectionChangeBody({ request }: { request: PermissionRequest }) {
  const { rawInput } = request.toolCall;
  const [title, tool = ""] = (request.policy?.reason ?? "").split(": ");
  const found = request.policy?.privateDetails ?? [];
  const details = found.map((item) => visibleText(item.text)).filter(Boolean);
  const fields = rawInput && typeof rawInput === "object" ? Object.entries(rawInput) : [];
  return (
    <div className="approval-network">
      <div className="approval-network-title">{visibleText(title)}?</div>
      <code className="approval-connection-tool">{visibleText(tool)}</code>
      {found.length > 0 ? (
        <div className="approval-private" role="note">
          Check before you answer. This text includes{" "}
          {[...new Set(found.map((item) => item.label))].join(", ")}. It is marked below.
        </div>
      ) : null}
      <dl className="approval-fields">
        {fields.map(([name, value]) => {
          const text = asText(value);
          return (
            <div key={name} className={text.includes("\n") || text.length > 60 ? "is-long" : undefined}>
              <dt>{visibleText(name.replaceAll("_", " "))}</dt>
              <dd>
                <Marked text={text} details={details} />
              </dd>
            </div>
          );
        })}
      </dl>
    </div>
  );
}

/** `KEEP_NEW_FILES` in `agent/approvals.py`: files a command left, held outside the project. */
const KEEP_FILES_TOOL = "keep_new_files";
const KEEP_FILES_LABELS: Record<string, string> = { allow_once: "Keep in the project", reject_once: "Leave them out" };

/** The new files with their content, before the command that made them. */
function KeepFilesBody({ request }: { request: PermissionRequest }) {
  const { rawInput } = request.toolCall;
  const createdBy = visibleText(String(field(rawInput, "created_by") ?? ""));
  return (
    <div className="approval-network">
      <div className="approval-network-title">Keep these new files in the project?</div>
      <p className="approval-network-reason">{visibleText(request.policy?.reason ?? "")}</p>
      <HeldContent files={heldContent(rawInput)} />
      {createdBy ? (
        <details className="approval-details">
          <summary>The command that made them</summary>
          <pre className="approval-input approval-command">{createdBy}</pre>
        </details>
      ) : null}
    </div>
  );
}

const CONNECTION_LABELS: Record<string, string> = { allow_once: "Send", reject_once: "Don't send" };
const PROGRAM_LABELS: Record<string, string> = { allow_once: "Run", reject_once: "Don't run" };

const NETWORK_LABELS: Record<string, string> = {
  allow_once: "Allow once",
  allow_always: "Allow for this session",
  reject_once: "Not now",
  reject_always: "Not now",
};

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
  const isNetwork = request.toolCall.title === NETWORK_TOOL;
  const isConnection = policy?.category === CONNECTION_CATEGORY;
  const isKeepFiles = request.toolCall.title === KEEP_FILES_TOOL;
  const isProgram = isConnection && request.toolCall.title.startsWith("cli__");
  const connectionLabels = isProgram ? PROGRAM_LABELS : CONNECTION_LABELS;
  const labels = isNetwork ? NETWORK_LABELS : isConnection ? connectionLabels : isKeepFiles ? KEEP_FILES_LABELS : {};
  const labelFor = (option: PermissionOption): string => labels[option.optionId] ?? labels[option.kind] ?? option.name;
  const [editing, setEditing] = useState(false);
  const [pattern, setPattern] = useState(policy?.suggestedPattern ?? "");

  useEffect(() => {
    setEditing(false);
    setPattern(request.policy?.suggestedPattern ?? "");
    // A key meant for the prompt box must never send something to a service.
    const typing = document.activeElement;
    const midSentence = typing instanceof HTMLTextAreaElement && typing.value.trim() !== "";
    if (!(isConnection && midSentence)) cardRef.current?.focus();
    cardRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [request.requestId, request.policy?.suggestedPattern, isConnection]);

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
      aria-label={isNetwork ? "Network permission request" : isConnection ? "Service change request" : "Tool permission request"}
      aria-describedby={`approval-why-${request.requestId}`}
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      <div className="approval-header">
        <span className="approval-badge">
          <TriangleAlert className="approval-badge-icon" size={16} aria-hidden="true" />
          {isNetwork ? "Network access" : isProgram ? "Connected tool" : isConnection ? "Connected service" : "Approval needed"}
        </span>
        {isNetwork || isConnection || isKeepFiles ? null : <span className="approval-tool">{request.toolCall.title}</span>}
        {queueLength > 1 ? (
          <span className="approval-queue" aria-label={`1 of ${queueLength} approvals`}>
            1 of {queueLength}
          </span>
        ) : null}
      </div>

      {isNetwork ? (
        <NetworkRequestBody request={request} />
      ) : isConnection ? (
        <ConnectionChangeBody request={request} />
      ) : isKeepFiles ? (
        <KeepFilesBody request={request} />
      ) : (
        <ActionPreview request={request} />
      )}

      {request.approvalsNeeded && request.approvalsNeeded > 1 ? (
        <div className="approval-why approval-why-quiet">
          This needs {request.approvalsNeeded} different people. Your approval counts as one; one refusal stops it.
        </div>
      ) : null}

      <div
        className={isNetwork || isConnection ? "approval-why approval-why-quiet" : "approval-why"}
        id={`approval-why-${request.requestId}`}
      >
        {isConnection ? (
          <div>Nothing {isProgram ? "runs unless you press Run" : "is sent unless you press Send"}. This asks every time, at every access level.</div>
        ) : isNetwork ? (
          <details className="approval-details">
            <summary>Details</summary>
            <pre className="approval-input">{formatInputPreview(request.toolCall.rawInput)}</pre>
            {policy ? (
              <div className="approval-rule">
                <span className="approval-rule-label">Rule</span> <code>{policy.rule || policy.category}</code>
              </div>
            ) : null}
          </details>
        ) : policy ? (
          <>
            {isKeepFiles ? null : <div>{visibleText(policy.reason)}</div>}
            {/* The reason above is for everyone; the rule's own pattern waits for who wants it, as on the network card. */}
            <details className="approval-details">
              <summary>Details</summary>
              <div className="approval-rule">
                <span className="approval-rule-label">Rule</span> <code>{policy.rule || policy.category}</code>
                {policy.mode ? <span className="approval-rule-mode"> · approval mode {policy.mode}</span> : null}
              </div>
            </details>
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
                aria-label={labelFor(opt)}
                aria-keyshortcuts={key || undefined}
                onClick={() => choose(opt)}
              >
                {labelFor(opt)}
                {key ? <kbd className="approval-key">{key}</kbd> : null}
              </button>
            );
          })}
      </div>
    </div>
  );
}
