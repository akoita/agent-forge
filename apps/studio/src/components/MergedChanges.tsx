import { useEffect, useState } from "react";
import type { MergedChangesResponse } from "../types/workspace";
import { visibleText } from "../utils/visibleText";

/** How many changes the card lists before "Show all". */
const LISTED = 5;

interface MergedChangesProps {
  load: () => Promise<MergedChangesResponse>;
}

/** How many changes made here reached the main branch, and which ones, newest first. */
export function MergedChanges({ load }: MergedChangesProps) {
  const [found, setFound] = useState<MergedChangesResponse | null>(null);
  const [failed, setFailed] = useState(false);
  const [all, setAll] = useState(false);

  useEffect(() => {
    let cancelled = false;
    load().then(
      (answer) => {
        if (!cancelled) setFound(answer);
      },
      () => {
        if (!cancelled) setFailed(true);
      },
    );
    return () => {
      cancelled = true;
    };
  }, [load]);

  let summary = "Counting…";
  if (failed) summary = "Could not count them.";
  else if (found?.count) summary = `${found.count} change${found.count === 1 ? "" : "s"} on ${found.branch}`;
  else if (found?.branch) summary = `None yet. A change counts once it is on ${found.branch}.`;
  else if (found) summary = "";

  const changes = found?.changes ?? [];
  return (
    <section className="git-card-section" aria-label="Merged with Agent Forge">
      <h3>Merged with Agent Forge</h3>
      {summary ? <p role="status">{summary}</p> : null}
      {changes.length ? (
        <ul className="git-card-files git-card-merged">
          {(all ? changes : changes.slice(0, LISTED)).map((change) => {
            const title = visibleText(change.title);
            const maker = change.kind === "thread" ? "Super-Agent thread" : "Chat";
            return (
              <li key={`${change.id}-${change.commit}`} title={`${title}\n${maker}, commit ${change.commit.slice(0, 7)}`}>
                <time dateTime={change.date}>
                  {new Date(change.date).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}
                </time>
                <span className="git-card-subject">{title}</span>
              </li>
            );
          })}
        </ul>
      ) : null}
      {changes.length > LISTED && !all ? (
        <button type="button" className="git-card-link" onClick={() => setAll(true)}>
          Show all {changes.length}
        </button>
      ) : null}
      {found?.not_pulled ? (
        <p className="git-card-note">
          {found.not_pulled} more {found.not_pulled === 1 ? "pull request was" : "pull requests were"} merged. Pull{" "}
          {found.branch} to count {found.not_pulled === 1 ? "it" : "them"}.
        </p>
      ) : null}
      {found?.note ? <p className="git-card-note">{found.note}</p> : null}
    </section>
  );
}
