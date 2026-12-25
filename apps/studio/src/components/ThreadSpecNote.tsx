import { AlertTriangle, ClipboardCheck } from "lucide-react";
import type { SuperThread, ThreadSpec } from "../types/workspace";

const ICON = 14;

/** How the spec's checks did, in a few words; empty until they ran. */
export function specVerdict(spec: ThreadSpec): string {
  if (!spec.checked) return "";
  const ran = spec.passed.length + spec.failed.length;
  const failed = spec.failed.length > 0 ? `, failed: ${spec.failed.join(", ")}` : "";
  return `${spec.passed.length} of ${ran} checks passed${failed}`;
}

/** The approved spec a thread is held to: how its checks did, ignored edits, checks left to a person (#971). */
export function ThreadSpecNote({ thread }: { thread: SuperThread }) {
  const spec = thread.spec;
  if (!spec) return null;
  const verdict = specVerdict(spec);
  return (
    <div className="thread-spec" role="note" aria-label="Approved spec">
      <p className="thread-spec-line">
        <ClipboardCheck size={ICON} />
        <span>
          Held to the spec you approved: <strong>{spec.title}</strong>{" "}
          <code title={`Digest ${spec.digest}`}>{spec.digest.slice(0, 12)}</code>
          {verdict ? `. ${verdict}.` : null}
        </span>
      </p>
      {spec.edited.length > 0 ? (
        <p className="thread-spec-line thread-spec-warn">
          <AlertTriangle size={ICON} />
          <span>
            The worker edited {spec.edited.length === 1 ? "a frozen check file" : "frozen check files"}. Your approved{" "}
            {spec.edited.length === 1 ? "version was" : "versions were"} used, and the{" "}
            {spec.edited.length === 1 ? "edit is" : "edits are"} not in the change:{" "}
            {spec.edited.map((path, idx) => (
              <span key={path}>
                {idx > 0 ? ", " : null}
                <code>{path}</code>
              </span>
            ))}
          </span>
        </p>
      ) : null}
      {spec.by_hand.length > 0 ? (
        <details className="thread-spec-hand">
          <summary>
            {spec.by_hand.length === 1 ? "1 check is left to you" : `${spec.by_hand.length} checks are left to you`}
          </summary>
          <ul>
            {spec.by_hand.map((item) => (
              <li key={item.id}>
                <strong>{item.id}</strong> {item.requirement}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}
