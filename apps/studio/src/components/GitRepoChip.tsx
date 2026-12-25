import {
  ArrowDown,
  ArrowUp,
  ExternalLink,
  GitBranch,
  GitCommitHorizontal,
  GitPullRequest,
  GitPullRequestCreate,
  HardDrive,
  Server,
} from "lucide-react";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import type { FactoryReportResponse, GitHostKind, GitStatusEntry, GitStatusResponse, MergedChangesResponse } from "../types/workspace";
import { FactoryReport } from "./FactoryReport";
import { MergedChanges } from "./MergedChanges";

/** How many changed files the card lists before "and N more". */
const LISTED_FILES = 6;

interface GitRepoChipProps {
  status: GitStatusResponse;
  /** Open a changed file in the editor. */
  onOpenFile?: (path: string) => void;
  /** Asks the remote for newer commits when the card opens; resolves to why it could not, or "". */
  onCheck?: () => Promise<string>;
  /** Brings the branch up to date with a fast-forward. */
  onUpdate?: () => void;
  /** Counts the changes made here that are on the main branch. */
  loadMerged?: () => Promise<MergedChangesResponse>;
  /** Reads this month's cost, requests to people and rollbacks. */
  loadFactory?: () => Promise<FactoryReportResponse>;
}

interface ChangeCounts {
  staged: number;
  changed: number;
  untracked: number;
  conflicted: number;
}

const CONFLICT_CODES = new Set(["DD", "AU", "UD", "UA", "DU", "AA", "UU"]);

export function countChanges(entries: readonly GitStatusEntry[]): ChangeCounts {
  const counts: ChangeCounts = { staged: 0, changed: 0, untracked: 0, conflicted: 0 };
  for (const entry of entries) {
    const code = `${entry.index}${entry.worktree}`;
    if (code === "??") counts.untracked += 1;
    else if (CONFLICT_CODES.has(code)) counts.conflicted += 1;
    else {
      if (entry.index !== " ") counts.staged += 1;
      if (entry.worktree !== " ") counts.changed += 1;
    }
  }
  return counts;
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

/** "3 minutes ago", from a commit time in seconds. */
export function timeAgo(seconds: number, now = Date.now()): string {
  const diff = Math.max(0, Math.round(now / 1000 - seconds));
  const steps: [number, string][] = [
    [60 * 60 * 24 * 365, "year"],
    [60 * 60 * 24 * 30, "month"],
    [60 * 60 * 24 * 7, "week"],
    [60 * 60 * 24, "day"],
    [60 * 60, "hour"],
    [60, "minute"],
  ];
  for (const [size, unit] of steps) {
    if (diff >= size) return `${plural(Math.floor(diff / size), unit)} ago`;
  }
  return "just now";
}

const HOST_LABEL: Record<GitHostKind, string> = {
  github: "GitHub",
  gitlab: "GitLab",
  bitbucket: "Bitbucket",
  local: "Folder on this computer",
  other: "Git host",
};

function HostIcon({ kind }: { kind: GitHostKind }) {
  const props = { size: 16, "aria-hidden": true } as const;
  // lucide-react 1.x dropped brand logos, so every remote host shares one icon;
  // the label beside it names the host.
  if (kind === "local") return <HardDrive {...props} />;
  return <Server {...props} />;
}

function fileStatusLabel(entry: GitStatusEntry): string {
  const code = `${entry.index}${entry.worktree}`;
  if (code === "??") return "U";
  if (CONFLICT_CODES.has(code)) return "!";
  return (entry.worktree !== " " ? entry.worktree : entry.index).trim() || "M";
}

function fileStatusClass(label: string): string {
  if (label === "U" || label === "A") return "is-new";
  if (label === "D") return "is-gone";
  if (label === "!") return "is-conflict";
  return "";
}

function LinkButton({ href, icon, children }: { href: string; icon: ReactNode; children: ReactNode }) {
  return (
    <a className="git-card-link" href={href} target="_blank" rel="noreferrer noopener">
      {icon}
      <span>{children}</span>
      <ExternalLink size={12} aria-hidden="true" className="git-card-link-out" />
    </a>
  );
}

/**
 * The branch in the top bar. It shows the branch, unpushed and unpulled
 * commits, and whether there are uncommitted changes; clicking it opens a card
 * with the details and links to the repository's host.
 */
export function GitRepoChip({ status, onOpenFile, onCheck, onUpdate, loadMerged, loadFactory }: GitRepoChipProps) {
  const [open, setOpen] = useState(false);
  const [checking, setChecking] = useState(false);
  const [checkNote, setCheckNote] = useState("");
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const cardId = useId();

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [open]);

  const check = async (): Promise<void> => {
    if (!onCheck || checking) return;
    setChecking(true);
    setCheckNote("");
    try {
      setCheckNote(await onCheck());
    } catch {
      setCheckNote("Could not check for newer commits.");
    } finally {
      setChecking(false);
    }
  };

  const ahead = status.ahead ?? 0;
  const behind = status.behind ?? 0;
  const counts = countChanges(status.entries);
  const dirty = status.entries.length;
  const head = status.head ?? null;
  const remote = status.remote ?? null;
  const upstream = status.upstream ?? "";

  const name = status.detached ? (head?.short_sha ?? "detached") : status.branch || "no branch";
  const chipTitle = [
    status.detached ? `Detached HEAD at ${head?.short_sha ?? "?"}` : `Branch ${status.branch}`,
    ahead ? `${plural(ahead, "commit")} to push` : "",
    behind ? `${plural(behind, "commit")} to pull` : "",
    dirty ? `${plural(dirty, "uncommitted change")}` : "",
  ]
    .filter(Boolean)
    .join(" · ");

  let sync: ReactNode;
  if (status.detached) {
    sync = <>Not on a branch. Commits made here are easy to lose: create a branch to keep them.</>;
  } else if (status.unborn) {
    sync = <>No commits yet on this branch.</>;
  } else if (status.upstream_gone) {
    sync = (
      <>
        <code>{upstream}</code> was deleted on the remote.
      </>
    );
  } else if (!upstream) {
    sync = remote ? <>Not pushed to {remote.name} yet.</> : <>This repository has no remote.</>;
  } else if (!ahead && !behind) {
    sync = (
      <>
        Up to date with <code>{upstream}</code>.
      </>
    );
  } else {
    sync = (
      <span className="git-card-sync-counts">
        {ahead ? (
          <span>
            <ArrowUp size={14} aria-hidden="true" /> {plural(ahead, "commit")} to push
          </span>
        ) : null}
        {behind ? (
          <span>
            <ArrowDown size={14} aria-hidden="true" /> {plural(behind, "commit")} to pull
          </span>
        ) : null}
      </span>
    );
  }

  const changeParts = [
    counts.conflicted ? `${counts.conflicted} in conflict` : "",
    counts.staged ? `${counts.staged} staged` : "",
    counts.changed ? `${counts.changed} changed` : "",
    counts.untracked ? `${counts.untracked} new` : "",
  ].filter(Boolean);
  const links = remote?.links ?? {};

  return (
    <div
      className="git-chip-root"
      ref={rootRef}
      onKeyDown={(event) => {
        if (event.key === "Escape" && open) {
          setOpen(false);
          triggerRef.current?.focus();
        }
      }}
    >
      <button
        type="button"
        ref={triggerRef}
        className={`studio-branch-pill git-chip${open ? " is-open" : ""}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? cardId : undefined}
        title={chipTitle}
        onClick={() => {
          if (!open) void check();
          setOpen(!open);
        }}
      >
        <GitBranch size={13} aria-hidden="true" />
        <span className="git-chip-name">{name}</span>
        {ahead ? (
          <span className="git-chip-count" aria-label={`${ahead} to push`}>
            <ArrowUp size={11} aria-hidden="true" />
            {ahead}
          </span>
        ) : null}
        {behind ? (
          <span className="git-chip-count" aria-label={`${behind} to pull`}>
            <ArrowDown size={11} aria-hidden="true" />
            {behind}
          </span>
        ) : null}
        {dirty ? <span className="git-chip-dirty" aria-label={`${dirty} uncommitted`} /> : null}
      </button>

      {open ? (
        <div
          id={cardId}
          className="git-card"
          role="dialog"
          aria-label="Git repository"
        >
          <div className="git-card-head">
            <GitBranch size={18} aria-hidden="true" />
            <div className="git-card-branch">
              <strong>{status.detached ? `Detached at ${head?.short_sha ?? "?"}` : status.branch}</strong>
              {upstream && !status.upstream_gone ? <span>tracks {upstream}</span> : null}
            </div>
          </div>

          <section className="git-card-section">
            <h3>Sync</h3>
            <p>{sync}</p>
            {!upstream || status.upstream_gone ? null : checking ? (
              <p className="git-card-note" role="status">Checking for newer commits…</p>
            ) : checkNote ? (
              <p className="git-card-note" role="status">{checkNote}</p>
            ) : null}
            {behind && !ahead && onUpdate ? (
              <button
                type="button"
                className="git-card-link"
                disabled={checking}
                title="Bring in the newer commits. Your uncommitted changes are never overwritten."
                onClick={() => {
                  setOpen(false);
                  onUpdate();
                }}
              >
                <ArrowDown size={14} aria-hidden="true" /> Update {status.branch}
              </button>
            ) : behind && ahead ? (
              <p className="git-card-note">Both sides have new commits: run git pull and choose merge or rebase.</p>
            ) : null}
          </section>

          <section className="git-card-section">
            <h3>Uncommitted changes</h3>
            {dirty ? (
              <>
                <p>
                  {plural(dirty, "file")}: {changeParts.join(", ")}
                </p>
                <ul className="git-card-files">
                  {status.entries.slice(0, LISTED_FILES).map((entry) => (
                    <li key={entry.path}>
                      <span className={`git-card-file-status ${fileStatusClass(fileStatusLabel(entry))}`}>
                        {fileStatusLabel(entry)}
                      </span>
                      {onOpenFile && !entry.path.endsWith("/") && !entry.path.includes(" -> ") ? (
                        <button
                          type="button"
                          className="git-card-file"
                          onClick={() => {
                            setOpen(false);
                            onOpenFile(entry.path);
                          }}
                        >
                          {entry.path}
                        </button>
                      ) : (
                        <span className="git-card-file">{entry.path}</span>
                      )}
                    </li>
                  ))}
                </ul>
                {dirty > LISTED_FILES ? <p className="git-card-note">and {dirty - LISTED_FILES} more</p> : null}
              </>
            ) : (
              <p>None. The working tree is clean.</p>
            )}
          </section>

          {head ? (
            <section className="git-card-section">
              <h3>Last commit</h3>
              <p className="git-card-commit">
                <GitCommitHorizontal size={14} aria-hidden="true" />
                {links.commit ? (
                  <a href={links.commit} target="_blank" rel="noreferrer noopener">
                    <code>{head.short_sha}</code>
                  </a>
                ) : (
                  <code>{head.short_sha}</code>
                )}
                <span className="git-card-subject">{head.subject}</span>
              </p>
              {head.time ? <p className="git-card-note">{timeAgo(head.time)}</p> : null}
            </section>
          ) : null}

          {loadMerged && !status.unborn ? <MergedChanges load={loadMerged} /> : null}
          {loadFactory && !status.unborn ? <FactoryReport load={loadFactory} /> : null}

          {remote ? (
            <section className="git-card-section git-card-remote">
              <h3>Remote</h3>
              <p className="git-card-host">
                <HostIcon kind={remote.kind} />
                <span>
                  <strong>{HOST_LABEL[remote.kind]}</strong>{" "}
                  <span className="git-card-repo">
                    {remote.kind === "local" ? remote.url : `${remote.host}/${remote.path}`}
                  </span>
                </span>
              </p>
              {links.repo ? (
                <div className="git-card-links">
                  <LinkButton href={links.repo} icon={<HostIcon kind={remote.kind} />}>
                    Repository
                  </LinkButton>
                  {links.branch ? (
                    <LinkButton href={links.branch} icon={<GitBranch size={14} aria-hidden="true" />}>
                      Branch
                    </LinkButton>
                  ) : null}
                  {links.pulls ? (
                    <LinkButton href={links.pulls} icon={<GitPullRequest size={14} aria-hidden="true" />}>
                      {remote.kind === "gitlab" ? "Merge requests" : "Pull requests"}
                    </LinkButton>
                  ) : null}
                  {links.new_pull ? (
                    <LinkButton
                      href={links.new_pull}
                      icon={<GitPullRequestCreate size={14} aria-hidden="true" />}
                    >
                      {remote.kind === "gitlab" ? "New merge request" : "New pull request"}
                    </LinkButton>
                  ) : null}
                </div>
              ) : null}
              {remote.kind === "other" ? (
                <p className="git-card-note">Studio guessed this web address from the remote URL.</p>
              ) : null}
            </section>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
