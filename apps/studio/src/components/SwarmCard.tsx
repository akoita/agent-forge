import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  CircleSlash,
  Clock,
  Columns2,
  FileDiff,
  GitMerge,
  Loader2,
  Scale,
  ShieldCheck,
  FlaskConical,
  Wrench,
  Users,
  XCircle,
} from "lucide-react";
import type { ToolCallEntry } from "./ToolCallCard";
import { statusLook } from "./SuperAgentPanel";
import type {
  SuperSwarm,
  SwarmCandidate,
  SwarmClaim,
  SwarmHypothesis,
  SwarmDetailResponse,
  SwarmJudgment,
  SwarmMemberRow,
  SwarmState,
} from "../types/workspace";

const ICON = 14;

type Tone = "neutral" | "info" | "warn" | "danger" | "success" | "muted";

/** Label, color and icon of a swarm state. */
export function swarmStateLook(state: SwarmState): { label: string; tone: Tone; icon: ReactNode } {
  switch (state) {
    case "awaiting_approval":
      return { label: "Waiting for approval", tone: "warn", icon: <Clock size={ICON} /> };
    case "running":
      return { label: "Running", tone: "info", icon: <Loader2 size={ICON} className="super-spin" /> };
    case "selecting":
      return { label: "Choose a result", tone: "warn", icon: <Columns2 size={ICON} /> };
    case "ready":
      return { label: "Ready to merge", tone: "success", icon: <CheckCircle2 size={ICON} /> };
    case "integrated":
      return { label: "Merged", tone: "success", icon: <GitMerge size={ICON} /> };
    case "cancelled":
      return { label: "Cancelled", tone: "muted", icon: <CircleSlash size={ICON} /> };
    case "failed":
      return { label: "Failed", tone: "danger", icon: <XCircle size={ICON} /> };
  }
}

const PATTERN_LABELS: Record<string, string> = {
  best_of_n: "Best of N",
  split: "Split",
  review: "Review",
  hypothesis: "Hypotheses",
};

export function patternLabel(pattern: string): string {
  return PATTERN_LABELS[pattern] ?? pattern;
}

/** "$0.04", "$0.0012": dollars with enough digits to see small runs. */
export function formatUsd(value: number): string {
  if (value > 0 && value < 0.01) return `$${value.toFixed(4)}`;
  return `$${value.toFixed(2)}`;
}

/** "980", "14.6k", "1.2M" tokens. */
export function formatTokens(value: number): string {
  if (value < 1000) return String(value);
  if (value < 1_000_000) return `${(value / 1000).toFixed(1)}k`;
  return `${(value / 1_000_000).toFixed(1)}M`;
}

/** The swarm id a supervisor tool call is about: from its output, else its input. */
export function swarmIdOf(entry: ToolCallEntry): string {
  const texts: string[] = [];
  if (typeof entry.rawOutput === "string") texts.push(entry.rawOutput);
  for (const block of entry.content) {
    if (block.type === "content" && block.content.type === "text") texts.push(block.content.text);
  }
  for (const text of texts) {
    const match = /`(swm-[0-9a-f]+)`/.exec(text);
    if (match) return match[1];
  }
  const input = entry.rawInput as { swarm_id?: unknown } | undefined;
  return typeof input?.swarm_id === "string" ? input.swarm_id : "";
}

/** Lanes shown folded: members that never started, wait their turn, or were cancelled. */
const FOLDED: ReadonlySet<SwarmMemberRow["status"]> = new Set(["planned", "queued", "cancelled"]);

const ACTIVE_STATES: ReadonlySet<SwarmState> = new Set(["awaiting_approval", "running", "selecting", "ready"]);

export function isSwarmOpen(swarm: Pick<SuperSwarm, "state">): boolean {
  return ACTIVE_STATES.has(swarm.state);
}

function UsageMeter({ swarm }: { swarm: SuperSwarm }) {
  const cap = swarm.caps.max_cost_usd;
  const used = swarm.usage.cost_usd;
  // A started swarm always shows a sliver, so the bar never reads as broken.
  const pct = cap > 0 ? Math.min(100, Math.max(used > 0 ? 2 : 0, Math.round((used / cap) * 100))) : 0;
  const tone = pct >= 90 ? "danger" : pct >= 70 ? "warn" : "info";
  return (
    <div className={`swarm-usage tone-${tone}`}>
      <div
        className="swarm-usage-bar"
        role="meter"
        aria-label="Cost against the cap"
        aria-valuemin={0}
        aria-valuemax={cap}
        aria-valuenow={used}
      >
        <span style={{ width: `${pct}%` }} />
      </div>
      <span className="swarm-usage-text">
        {formatUsd(used)} of {formatUsd(cap)} · {formatTokens(swarm.usage.tokens)} tokens
      </span>
    </div>
  );
}

/** Split parts: what a part builds on, how it is checked, and whether it is on the swarm branch. */
function laneNote(member: SwarmMemberRow): string {
  const notes: string[] = [];
  if (member.depends_on?.length) notes.push(`After ${member.depends_on.join(", ")}`);
  if (member.check_command) notes.push(`Checked with ${member.check_command}`);
  if (member.merged) notes.push("On the swarm branch");
  if (member.restarts) notes.push("Restarted after a conflict");
  return notes.join(" · ");
}

function MemberLane({ member, onOpen }: { member: SwarmMemberRow; onOpen?: (threadId: string) => void }) {
  const look =
    member.status === "planned"
      ? { label: "Planned", tone: "muted" as Tone, icon: <Clock size={ICON} /> }
      : statusLook(member.status);
  const label = member.model ? `${member.title} · ${member.model}` : member.title;
  return (
    <li className={`swarm-lane tone-${look.tone}`}>
      <span className="thread-row-icon">{look.icon}</span>
      <div className="swarm-lane-text">
        {member.thread_id && onOpen ? (
          <button
            type="button"
            className="swarm-lane-title"
            aria-label={`Open thread ${member.title}`}
            onClick={() => onOpen(member.thread_id)}
          >
            {label}
          </button>
        ) : (
          <span className="swarm-lane-title">{label}</span>
        )}
        {laneNote(member) ? <span className="swarm-lane-sub">{laneNote(member)}</span> : null}
        {member.detail && member.status !== "running" ? (
          <span className="swarm-lane-sub" title={member.detail}>
            {member.detail}
          </span>
        ) : null}
      </div>
      <span className="swarm-lane-status">{look.label}</span>
      <span className="swarm-lane-cost">
        {formatTokens(member.tokens)} · {formatUsd(member.cost_usd)}
      </span>
    </li>
  );
}

/** Every member as a lane. Waiting and cancelled lanes fold into one line; failed ones stay. */
export function SwarmLanes({ swarm, onOpenThread }: { swarm: SuperSwarm; onOpenThread?: (threadId: string) => void }) {
  const [showFolded, setShowFolded] = useState(false);
  const shown = swarm.members.filter((m) => !FOLDED.has(m.status));
  const folded = swarm.members.filter((m) => FOLDED.has(m.status));
  const foldedSummary = useMemo(() => {
    const counts = new Map<string, number>();
    for (const m of folded) {
      const word = m.status === "cancelled" ? "cancelled" : "waiting";
      counts.set(word, (counts.get(word) ?? 0) + 1);
    }
    return [...counts.entries()].map(([word, n]) => `${n} ${word}`).join(", ");
  }, [folded]);
  return (
    <ul className="swarm-lanes" aria-label="Members">
      {shown.map((m, i) => (
        <MemberLane key={m.thread_id || `planned-${i}`} member={m} onOpen={onOpenThread} />
      ))}
      {folded.length > 0 ? (
        <li className="swarm-lane-folded">
          <button type="button" className="super-btn super-btn-quiet" aria-expanded={showFolded} onClick={() => setShowFolded((p) => !p)}>
            {showFolded ? <ChevronDown size={ICON} /> : <ChevronRight size={ICON} />}
            {foldedSummary}
          </button>
        </li>
      ) : null}
      {showFolded
        ? folded.map((m, i) => <MemberLane key={m.thread_id || `folded-${i}`} member={m} onOpen={onOpenThread} />)
        : null}
    </ul>
  );
}

interface SwarmCardProps {
  swarm: SuperSwarm;
  busy: boolean;
  onOpen: () => void;
  onOpenThread?: (threadId: string) => void;
  onCancel?: () => void;
}

/** One swarm as a card in the chat: goal, cost against the cap, and one lane per member. */
export function SwarmCard({ swarm, busy, onOpen, onOpenThread, onCancel }: SwarmCardProps) {
  const look = swarmStateLook(swarm.state);
  const canCompare = swarm.pattern === "best_of_n" && ["selecting", "ready", "integrated"].includes(swarm.state);
  const firstLine = swarm.detail.split("\n")[0];
  return (
    <section className={`swarm-card tone-${look.tone}`} aria-label={`Swarm ${swarm.title}`}>
      <header className="swarm-card-head">
        <span className="thread-row-icon">
          <Users size={ICON} />
        </span>
        <div className="swarm-card-text">
          <span className="swarm-card-title">{swarm.title}</span>
          <span className="swarm-card-sub" title={swarm.goal}>
            {patternLabel(swarm.pattern)} · {swarm.members.length} members · {swarm.goal}
          </span>
        </div>
        <span className="thread-card-status">
          {look.icon}
          {look.label}
        </span>
      </header>
      <UsageMeter swarm={swarm} />
      <SwarmLanes swarm={swarm} onOpenThread={onOpenThread} />
      {firstLine && swarm.state !== "running" ? <p className="swarm-card-detail">{firstLine}</p> : null}
      <div className="thread-card-actions">
        <button type="button" className={`super-btn ${canCompare ? "super-btn-primary" : "super-btn-quiet"}`} onClick={onOpen}>
          {canCompare ? (
            <>
              <Columns2 size={ICON} /> Compare
            </>
          ) : (
            <>
              Open <ChevronRight size={ICON} />
            </>
          )}
        </button>
        {isSwarmOpen(swarm) && onCancel ? (
          <button type="button" className="super-btn super-btn-danger" disabled={busy} onClick={onCancel}>
            <CircleSlash size={ICON} /> Stop swarm
          </button>
        ) : null}
      </div>
    </section>
  );
}

/** The header chip that opens the swarm menu; swarms are experimental. */
export function SwarmsToggle({
  swarms,
  enabled,
  open,
  onToggle,
}: {
  swarms: SuperSwarm[];
  enabled: boolean;
  open: boolean;
  onToggle: () => void;
}) {
  const running = swarms.filter(isSwarmOpen).length;
  return (
    <button
      type="button"
      className="thread-list-head swarms-toggle"
      aria-expanded={open}
      aria-controls="super-swarm-list"
      title={open ? "Hide swarms" : "Swarms: several threads on one goal (experimental)"}
      onClick={onToggle}
    >
      {open ? <ChevronDown size={ICON} /> : <ChevronRight size={ICON} />}
      <Users size={ICON} aria-hidden="true" />
      <span className="thread-list-title">Swarms</span>
      {swarms.length > 0 ? <span className="thread-list-total">{swarms.length}</span> : null}
      {running > 0 ? <span className="thread-counts">{running} open</span> : null}
      {enabled ? null : <span className="swarms-off">off</span>}
      <span className="experimental-badge">Experimental</span>
    </button>
  );
}

/** Example asks that make the Super-Agent propose each swarm pattern. */
const SWARM_EXAMPLES: { pattern: string; ask: string }[] = [
  { pattern: "Best of N", ask: "Try this three ways and let me pick the best." },
  { pattern: "Split", ask: "Build the endpoint and its docs in parallel." },
  { pattern: "Review", ask: "Review my uncommitted changes with a swarm." },
  { pattern: "Hypothesis", ask: "Find out why tests/test_api.py fails." },
];

/** The swarm menu: what swarms are, the folder's on/off switch, and every swarm. */
export function SwarmsPanel({
  swarms,
  enabled,
  selectedId,
  onSelect,
  onSetEnabled,
}: {
  swarms: SuperSwarm[];
  enabled: boolean;
  selectedId: string | null;
  onSelect: (id: string) => void;
  onSetEnabled?: (enabled: boolean) => void;
}) {
  return (
    <section className="thread-list swarm-list" id="super-swarm-list" aria-label="Swarms">
      <div className="swarm-intro">
        <p>
          A swarm runs several threads on one goal and keeps one result. Each member costs about one thread, so the
          Super-Agent proposes a swarm only when it is worth it, and you approve every plan with its cost estimate
          first.
        </p>
        <div className="swarm-intro-row">
          <span className={`swarm-state-line${enabled ? " is-on" : ""}`}>
            {enabled ? "On for this folder" : "Off for this folder"}
          </span>
          {onSetEnabled ? (
            <button
              type="button"
              className={enabled ? "super-btn" : "super-btn super-btn-primary"}
              onClick={() => onSetEnabled(!enabled)}
            >
              {enabled ? "Turn off" : "Turn on swarms"}
            </button>
          ) : null}
        </div>
        {enabled ? (
          <ul className="swarm-examples" aria-label="Try asking">
            {SWARM_EXAMPLES.map((ex) => (
              <li key={ex.pattern}>
                <span className="swarm-example-pattern">{ex.pattern}</span>
                <span className="swarm-example-ask">&ldquo;{ex.ask}&rdquo;</span>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
      {swarms.length > 0 ? (
        <ul className="swarm-list-rows">
          {swarms.map((s) => {
            const look = swarmStateLook(s.state);
            return (
              <li key={s.id}>
                <button
                  type="button"
                  className={`swarm-list-row tone-${look.tone}${s.id === selectedId ? " is-selected" : ""}`}
                  onClick={() => onSelect(s.id)}
                >
                  <span className="thread-row-icon">{look.icon}</span>
                  <span className="swarm-list-name">{s.title}</span>
                  <span className="swarm-list-meta">
                    {look.label} · {formatUsd(s.usage.cost_usd)}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      ) : null}
    </section>
  );
}

/** A unified diff, cut to its first lines until the user asks for all of it. */
function PatchBlock({ patch }: { patch: string | null | undefined }) {
  const [all, setAll] = useState(false);
  if (patch === undefined) return <p className="swarm-compare-muted">Loading the change…</p>;
  if (patch === null) return <p className="swarm-compare-muted">The change could not be loaded.</p>;
  if (!patch.trim()) return <p className="swarm-compare-muted">No changes.</p>;
  const lines = patch.split("\n");
  const limit = 80;
  const shown = all ? lines : lines.slice(0, limit);
  return (
    <div className="swarm-patch">
      <pre aria-label="Change">
        {shown.map((line, i) => (
          <span
            key={i}
            className={
              line.startsWith("+") && !line.startsWith("+++")
                ? "is-add"
                : line.startsWith("-") && !line.startsWith("---")
                  ? "is-del"
                  : line.startsWith("@@")
                    ? "is-hunk"
                    : undefined
            }
          >
            {line}
            {"\n"}
          </span>
        ))}
      </pre>
      {lines.length > limit ? (
        <button type="button" className="super-btn super-btn-quiet" onClick={() => setAll((p) => !p)}>
          {all ? "Show less" : `Show all ${lines.length} lines`}
        </button>
      ) : null}
    </div>
  );
}

/** "Judge's pick · 82%": the judge's recommendation with its confidence. */
export function judgeBadgeText(judgment: SwarmJudgment | undefined): string {
  const pct = judgment?.confidence;
  return typeof pct === "number" ? `Judge's pick · ${Math.round(pct * 100)}%` : "Judge's pick";
}

function CandidateColumn({
  candidate,
  patch,
  judgment,
  judgeReason,
  canChoose,
  busy,
  onChoose,
  onOpenThread,
  onReviewDiff,
}: {
  candidate: SwarmCandidate;
  patch: string | null | undefined;
  judgment?: SwarmJudgment;
  judgeReason: string;
  canChoose: boolean;
  busy: boolean;
  onChoose?: () => void;
  onOpenThread?: () => void;
  onReviewDiff?: () => void;
}) {
  const diff = candidate.diff;
  return (
    <article
      className={`swarm-candidate${candidate.chosen ? " is-chosen" : ""}`}
      aria-label={`Candidate ${candidate.title}`}
    >
      <header className="swarm-candidate-head">
        <h3>{candidate.title}</h3>
        {candidate.model ? <span className="swarm-candidate-model">{candidate.model}</span> : null}
        {candidate.recommended ? (
          <span className="thread-badge tone-info" title={judgment?.policies?.length ? `Answered by: ${judgment.policies.join(", ")}` : undefined}>
            <Scale size={ICON} /> {judgeBadgeText(judgment)}
          </span>
        ) : null}
        {candidate.chosen ? (
          <span className="thread-badge tone-success">
            <CheckCircle2 size={ICON} /> Chosen
          </span>
        ) : null}
      </header>
      <dl className="swarm-candidate-facts">
        <div className={candidate.checked ? "tone-success" : "tone-warn"}>
          <dt>Check</dt>
          <dd>
            {candidate.checked ? <CheckCircle2 size={ICON} /> : <AlertTriangle size={ICON} />}
            {candidate.check_summary || (candidate.checked ? "Passed" : "Not checked")}
          </dd>
        </div>
        <div>
          <dt>Change</dt>
          <dd>
            {diff ? (
              <>
                {diff.files} {diff.files === 1 ? "file" : "files"}, <span className="is-add">+{diff.insertions}</span>{" "}
                <span className="is-del">−{diff.deletions}</span>
              </>
            ) : (
              "Unknown"
            )}
          </dd>
        </div>
        <div>
          <dt>Cost</dt>
          <dd>
            {formatTokens(candidate.tokens)} tokens · {formatUsd(candidate.cost_usd)}
          </dd>
        </div>
      </dl>
      {candidate.note ? <p className="swarm-candidate-note">“{candidate.note}”</p> : null}
      {judgeReason ? (
        <p className="swarm-candidate-judge">
          <strong>Judge:</strong> {judgeReason}
        </p>
      ) : null}
      <PatchBlock patch={patch} />
      <div className="thread-card-actions swarm-candidate-actions">
        {canChoose && onChoose && !candidate.chosen ? (
          <button type="button" className="super-btn super-btn-primary" disabled={busy} onClick={onChoose}>
            Choose {candidate.title}
          </button>
        ) : null}
        {onReviewDiff ? (
          <button type="button" className="super-btn" disabled={busy} onClick={onReviewDiff}>
            <FileDiff size={ICON} /> Review diff
          </button>
        ) : null}
        {onOpenThread ? (
          <button type="button" className="super-btn super-btn-quiet" onClick={onOpenThread}>
            Open thread <ChevronRight size={ICON} />
          </button>
        ) : null}
      </div>
    </article>
  );
}

const VERDICT_LOOK: Record<SwarmClaim["verdict"], { label: string; tone: Tone }> = {
  holds: { label: "Holds", tone: "danger" },
  unclear: { label: "Unclear", tone: "warn" },
  unchecked: { label: "Not checked", tone: "warn" },
  pending: { label: "Checking", tone: "info" },
  refuted: { label: "Refuted", tone: "muted" },
};

function ClaimRow({ claim }: { claim: SwarmClaim }) {
  const look = VERDICT_LOOK[claim.verdict] ?? VERDICT_LOOK.unclear;
  const where = claim.file ? `${claim.file}${claim.line ? `:${claim.line}` : ""}` : "";
  return (
    <li className={`swarm-claim tone-${look.tone}`}>
      <div className="swarm-claim-head">
        <span className={`thread-badge tone-${look.tone}`}>{look.label}</span>
        <strong>{claim.title}</strong>
        {where ? <code>{where}</code> : null}
      </div>
      {claim.detail ? <p>{claim.detail}</p> : null}
      {claim.reason ? <p className="swarm-compare-muted">Checker: {claim.reason}</p> : null}
    </li>
  );
}

const HYPOTHESIS_LOOK: Record<SwarmHypothesis["verdict"], { label: string; tone: Tone }> = {
  supported: { label: "Supported", tone: "danger" },
  inconclusive: { label: "Inconclusive", tone: "warn" },
  rejected: { label: "Rejected", tone: "muted" },
};

/** A hypothesis swarm's verdicts: supported first, each with its evidence. */
function HypothesisReport({ rows }: { rows: SwarmHypothesis[] }) {
  const order = { supported: 0, inconclusive: 1, rejected: 2 } as const;
  const sorted = [...rows].sort((a, b) => (order[a.verdict] ?? 1) - (order[b.verdict] ?? 1));
  const held = rows.filter((r) => r.verdict === "supported").length;
  return (
    <section className="thread-section" aria-label="Hypotheses">
      <h3>
        <FlaskConical size={ICON} /> {held} of {rows.length} hypotheses held up
      </h3>
      <ul className="swarm-claims">
        {sorted.map((r) => {
          const look = HYPOTHESIS_LOOK[r.verdict] ?? HYPOTHESIS_LOOK.inconclusive;
          return (
            <li key={r.thread_id || r.title} className={`swarm-claim tone-${look.tone}`}>
              <div className="swarm-claim-head">
                <span className={`thread-badge tone-${look.tone}`}>{look.label}</span>
                <strong>{r.hypothesis || r.title}</strong>
              </div>
              {r.evidence ? <p>{r.evidence}</p> : null}
              {r.status !== "ok" ? <p className="swarm-compare-muted">The investigator gave no readable verdict.</p> : null}
              {r.verdict === "supported" && r.fix ? <p className="swarm-compare-muted">Suggested fix: {r.fix}</p> : null}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/** A review swarm's claims: the ones that hold first, refuted ones folded away. */
function ReviewReport({ claims }: { claims: SwarmClaim[] }) {
  const kept = claims.filter((c) => c.verdict !== "refuted");
  const refuted = claims.filter((c) => c.verdict === "refuted");
  return (
    <section className="thread-section" aria-label="Review report">
      <h3>
        <ShieldCheck size={ICON} /> {kept.length} of {claims.length} claims hold
      </h3>
      {claims.length === 0 ? <p className="swarm-compare-muted">The reviewers found nothing to report.</p> : null}
      <ul className="swarm-claims">
        {kept.map((c) => (
          <ClaimRow key={c.id} claim={c} />
        ))}
      </ul>
      {refuted.length > 0 ? (
        <details className="swarm-refuted">
          <summary>{refuted.length} refuted and dropped</summary>
          <ul className="swarm-claims">
            {refuted.map((c) => (
              <ClaimRow key={c.id} claim={c} />
            ))}
          </ul>
        </details>
      ) : null}
    </section>
  );
}

/** A split swarm's whole-goal check on its swarm branch. */
function GoalCheck({ swarm }: { swarm: SuperSwarm }) {
  const check = swarm.check ?? {};
  const look =
    check.status === "passed"
      ? { tone: "success", icon: <CheckCircle2 size={ICON} />, label: "Whole-goal check passed" }
      : check.status === "failed"
        ? { tone: "danger", icon: <XCircle size={ICON} />, label: "Whole-goal check failed" }
        : { tone: "warn", icon: <AlertTriangle size={ICON} />, label: "Not checked: no check command is set" };
  return (
    <section className={`thread-section swarm-goal-check tone-${look.tone}`} aria-label="Whole-goal check">
      <h3>
        {look.icon} {look.label}
      </h3>
      {check.status !== "unchecked" && check.summary ? <p>{check.summary}</p> : null}
      {swarm.branch ? (
        <p className="swarm-compare-muted">
          Swarm branch <code>{swarm.branch}</code>
        </p>
      ) : null}
    </section>
  );
}

export interface SwarmViewProps {
  detail: SwarmDetailResponse | null;
  /** The list row, shown while the full detail loads. */
  summary: SuperSwarm | null;
  busy: boolean;
  onBack: () => void;
  onChoose?: (threadId: string) => void;
  onIntegrate?: () => void;
  onCancel?: () => void;
  onOpenThread?: (threadId: string) => void;
  onReviewDiff?: (candidate: SwarmCandidate) => void;
  /** Loads a member's unified patch, for the side-by-side comparison. */
  loadPatch?: (threadId: string) => Promise<string>;
}

/** One swarm, full size: lanes, then the ready members side by side to choose from. */
export function SwarmView({
  detail,
  summary,
  busy,
  onBack,
  onChoose,
  onIntegrate,
  onCancel,
  onOpenThread,
  onReviewDiff,
  loadPatch,
}: SwarmViewProps) {
  const swarm = detail?.swarm ?? summary;
  const candidates = detail?.candidates ?? [];
  const [patches, setPatches] = useState<Record<string, string | null>>({});
  const ids = candidates.map((c) => c.thread_id).join(",");
  // The loader may be a new function on every render; only new candidates reload patches.
  const loader = useRef(loadPatch);
  loader.current = loadPatch;
  const canLoad = Boolean(loadPatch);
  useEffect(() => {
    const load = loader.current;
    if (!load || !ids) return undefined;
    let live = true;
    for (const id of ids.split(",")) {
      load(id).then(
        (patch) => live && setPatches((prev) => ({ ...prev, [id]: patch })),
        () => live && setPatches((prev) => ({ ...prev, [id]: null })),
      );
    }
    return () => {
      live = false;
    };
  }, [ids, canLoad]);

  const back = (
    <button type="button" className="super-btn super-btn-quiet" onClick={onBack}>
      <ArrowLeft size={ICON} /> Chat
    </button>
  );
  if (!swarm) {
    return (
      <div className="thread-view swarm-view">
        <div className="thread-view-head">{back}</div>
        <p className="thread-empty">
          <Loader2 size={ICON} className="super-spin" /> Loading the swarm…
        </p>
      </div>
    );
  }
  const look = swarmStateLook(swarm.state);
  const canChoose = swarm.state === "selecting" || swarm.state === "ready";
  const chosen = candidates.find((c) => c.chosen);
  const detailLines = swarm.detail.split("\n").filter(Boolean);
  const judgment = swarm.judgment;
  const judgeReason =
    swarm.selection.by === "judge" ? (swarm.selection.reason ?? "") : (judgment?.reason ?? "");
  const judgeNote = swarm.judging
    ? "The judge is comparing the ready members…"
    : judgment && !judgment.recommended && judgment.error
      ? `No judge's pick: ${judgment.error}`
      : "";

  return (
    <div className="thread-view swarm-view" aria-label={`Swarm ${swarm.title}`}>
      <div className="thread-view-head">
        {back}
        <div className="thread-view-title">
          <h2>{swarm.title}</h2>
          <div className="thread-view-meta">
            <span className={`thread-badge tone-${look.tone}`}>
              {look.icon}
              {look.label}
            </span>
            <span>{patternLabel(swarm.pattern)}</span>
            <span>{swarm.members.length} members</span>
          </div>
        </div>
      </div>
      <div className="thread-actions">
        {swarm.state === "ready" && (chosen || swarm.pattern === "split") && onIntegrate ? (
          <button type="button" className="super-btn super-btn-primary" disabled={busy} onClick={onIntegrate}>
            <GitMerge size={ICON} /> {chosen ? `Merge ${chosen.title}` : "Merge all parts"}
          </button>
        ) : null}
        {swarm.state === "ready" &&
        ((swarm.pattern === "review" && (swarm.report?.kept ?? 0) > 0) ||
          (swarm.pattern === "hypothesis" && (swarm.report?.supported ?? 0) > 0)) &&
        onIntegrate ? (
          <button type="button" className="super-btn super-btn-primary" disabled={busy} onClick={onIntegrate}>
            <Wrench size={ICON} /> Start a fix thread
          </button>
        ) : null}
        {isSwarmOpen(swarm) && onCancel ? (
          <button type="button" className="super-btn super-btn-danger" disabled={busy} onClick={onCancel}>
            <CircleSlash size={ICON} /> Stop swarm
          </button>
        ) : null}
      </div>
      <div className="thread-view-body">
        <section className="thread-section" aria-label="Goal">
          <h3>Goal</h3>
          <p className="swarm-goal">{swarm.goal}</p>
        </section>
        <UsageMeter swarm={swarm} />
        {detailLines.length > 0 ? (
          <section aria-label="Outcome" className="swarm-outcome">
            <p>{detailLines[0]}</p>
            {detailLines.length > 1 ? (
              <ul>
                {detailLines.slice(1).map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            ) : null}
          </section>
        ) : null}
        {swarm.pattern === "split" && swarm.check?.status ? <GoalCheck swarm={swarm} /> : null}
        {swarm.pattern === "review" && swarm.report?.claims ? <ReviewReport claims={swarm.report.claims} /> : null}
        {swarm.pattern === "hypothesis" && swarm.report?.hypotheses ? <HypothesisReport rows={swarm.report.hypotheses} /> : null}
        <section className="thread-section" aria-label="Members">
          <h3>Members</h3>
          <SwarmLanes swarm={swarm} onOpenThread={onOpenThread} />
        </section>
        {swarm.pattern === "best_of_n" && canChoose ? (
          <section className="thread-section" aria-label="Compare">
            <h3>Compare the ready members</h3>
            {judgeNote ? (
              <p className="swarm-compare-muted">
                {swarm.judging ? <Loader2 size={ICON} className="super-spin" /> : <Scale size={ICON} />} {judgeNote}
              </p>
            ) : null}
            {candidates.length === 0 ? (
              <p className="swarm-compare-muted">No member has a ready change to compare.</p>
            ) : (
              <div className="swarm-compare">
                {candidates.map((c) => (
                  <CandidateColumn
                    key={c.thread_id}
                    candidate={c}
                    patch={loadPatch ? patches[c.thread_id] : ""}
                    judgment={judgment}
                    judgeReason={
                      judgeReason && (swarm.selection.by === "judge" ? c.chosen : c.recommended) ? judgeReason : ""
                    }
                    canChoose={canChoose}
                    busy={busy}
                    onChoose={onChoose ? () => onChoose(c.thread_id) : undefined}
                    onOpenThread={onOpenThread ? () => onOpenThread(c.thread_id) : undefined}
                    onReviewDiff={onReviewDiff ? () => onReviewDiff(c) : undefined}
                  />
                ))}
              </div>
            )}
          </section>
        ) : null}
      </div>
    </div>
  );
}
