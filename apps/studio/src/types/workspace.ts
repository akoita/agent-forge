import type { ThemePreference } from "../theme/theme";
/** A definition from `/workspace/symbols`. */
export interface WorkspaceSymbol {
  name: string;
  kind: string;
  path: string;
  line: number;
  parent: string | null;
  signature: string;
}

export interface TreeEntry {
  path: string;
  name: string;
  kind: "file" | "directory";
  size: number;
  mtime_ns: number;
}

export interface WorkspaceFile {
  path: string;
  content: string;
  size: number;
  mtime_ns: number;
  encoding: string;
}

export interface GitStatusEntry {
  index: string;
  worktree: string;
  path: string;
}

/** Where a remote lives. `local` is a path on disk; `other` is an unknown host. */
export type GitHostKind = "github" | "gitlab" | "bitbucket" | "local" | "other";

export interface GitRemote {
  name: string;
  /** The remote's URL, never with credentials. */
  url: string;
  host: string;
  kind: GitHostKind;
  /** Repository path on the host, such as `owner/repo`. */
  path: string;
  web_url: string;
  links: Partial<Record<"repo" | "branch" | "pulls" | "new_pull" | "commit", string>>;
}

export interface GitHeadCommit {
  sha: string;
  short_sha: string;
  subject: string;
  /** Commit time in seconds since the epoch. */
  time: number | null;
}

/** One change made with Agent Forge that reached the main branch. */
export interface MergedChange {
  kind: "session" | "thread";
  id: string;
  title: string;
  /** When it reached the main branch, ISO 8601. */
  date: string;
  commit: string;
}

export interface MergedChangesResponse {
  count: number;
  /** The main branch, or empty when the project has none. */
  branch: string;
  /** Newest first. */
  changes: MergedChange[];
  /** Pull requests that were merged, but whose commit is not on this computer yet. */
  not_pulled: number;
  /** Why nothing or not everything could be counted, or empty. */
  note: string;
}

/** One month of factory metrics for the open project (`agent_forge/factory_metrics.py`). */
export interface FactoryReportResponse {
  /** The month, as YYYY-MM. */
  month: string;
  branch: string;
  verified: number;
  unverified: number;
  failed: number;
  merged: number;
  cost_usd: number;
  /** Null when no change finished verified. */
  cost_per_verified_change_usd: number | null;
  /** Tokens of models without a known price. */
  unpriced_tokens: number;
  interruptions: number;
  answered: number;
  /** How long answered requests waited for a person, in minutes. */
  waiting_minutes: number;
  still_waiting: number;
  rollbacks: { id: string; title: string; commit: string; reverted_by: string; date: string }[];
  notes: string[];
}

export interface GitStatusResponse {
  /** False when the open folder is not inside a git repository. Older bridges omit it. */
  is_repo?: boolean;
  branch: string;
  entries: GitStatusEntry[];
  /** Upstream ref such as `origin/main`, or "" when the branch is not pushed. */
  upstream?: string;
  /** Commits to push and to pull, as of the last fetch. */
  ahead?: number;
  behind?: number;
  /** The upstream branch was deleted on the remote. */
  upstream_gone?: boolean;
  detached?: boolean;
  /** The branch has no commits yet. */
  unborn?: boolean;
  head?: GitHeadCommit | null;
  remote?: GitRemote | null;
  error?: string;
  /** Why the remote could not be asked, after a check for newer commits. */
  check_note?: string;
}

export interface GitDiffResponse {
  diff: string;
  truncated: boolean;
  error?: string;
}

export type DiagnosticSeverity = "error" | "warning" | "info";

export interface EditorDiagnostic {
  path: string;
  line: number;
  column?: number;
  endLine?: number;
  endColumn?: number;
  severity: DiagnosticSeverity;
  message: string;
  source?: string;
}

export interface OpenTab {
  path: string;
  language: string;
  content: string;
  savedContent: string;
  dirty: boolean;
  loading?: boolean;
  /** Disk content that changed under unsaved edits; the editor shows a conflict bar. */
  diskContent?: string;
}

/** Files added, modified or deleted on disk, as pushed by `/ws/workspace/watch`. */
export interface WorkspaceChange {
  added: string[];
  modified: string[];
  deleted: string[];
}

export interface MemoryEntry {
  id: string;
  category: string;
  text: string;
  created_at: string;
}

/** One skill a run in this folder can load (`GET /workspace/extensions`). */
export interface ExtensionSkill {
  name: string;
  description: string;
  scope: "project" | "user" | "plugin" | "extra";
  plugin: string;
  location: string;
  modelInvocable: boolean;
  license: string;
  compatibility: string;
}

export interface ExtensionPlugin {
  name: string;
  version: string;
  description: string;
  scope: "user" | "path" | "project";
  format: "agent-plugins" | "claude-code";
  enabled: boolean;
  location: string;
  skills: string[];
  mcpServers: string[];
  hooks: number;
  notes: string[];
}

export interface ExtensionHook {
  event: string;
  standardEvent: string;
  matcher: string;
  command: string;
  name: string;
  source: string;
}

/** A project item left out until the user's own config allows it. */
export interface BlockedExtension {
  kind: "plugin" | "hooks";
  path: string;
  allow: string;
}

export interface ExtensionsResponse {
  skills: ExtensionSkill[];
  plugins: ExtensionPlugin[];
  hooks: ExtensionHook[];
  blocked: BlockedExtension[];
  warnings: string[];
}

/** A service the user connected (`GET /settings/connections`). It never holds a token. */
export interface ConnectionSummary {
  name: string;
  title: string;
  /** The server's address, the command that starts it, or the program's path. */
  where: string;
  /** A server with an address, a server on this computer, or a command-line tool. */
  kind: "web" | "server" | "program";
  /** Leading words of the program's commands that run without asking. */
  readCommands: string[];
  auth: "none" | "token" | "oauth";
  /** The catalog sets its rules, so there is nothing to review. */
  catalog: boolean;
  tokenHelp: string;
}

/** A service that comes ready to connect. */
export interface AvailableConnection extends ConnectionSummary {
  summary: string;
  website: string;
  /** Where a usable token was found already, or "". */
  tokenFrom: string;
}

export interface ConnectionToolInfo {
  name: string;
  description: string;
  rule: "read" | "change" | "off";
  reason: string;
  digest: string;
  needsReview: boolean;
  suggestedRead: boolean;
}

/** What an agent may do with a connection in the open project. */
export interface ConnectionDetails extends ConnectionSummary {
  error: string;
  /** Why its limits do not fit this project, or "". */
  problem: string;
  limits: Record<string, string>;
  tools: ConnectionToolInfo[];
}

export interface ConnectionsResponse {
  connections: ConnectionSummary[];
  available: AvailableConnection[];
}

export interface NewConnection {
  catalog?: string;
  name?: string;
  url?: string;
  command?: string;
  program?: string;
  readCommands?: string[];
  auth?: "none" | "token" | "oauth";
  tokenEnv?: string;
  limits?: Record<string, string>;
  token?: string;
}

/** Either the connection, or the page where the user signs in to finish it. */
export interface ConnectionResult {
  connection?: ConnectionDetails;
  signInUrl?: string;
}

export interface ConnectionsApi {
  list(): Promise<ConnectionsResponse>;
  add(connection: NewConnection): Promise<ConnectionResult>;
  signIn(name: string, token?: string): Promise<ConnectionResult>;
  /** Resolves once the user signed in on the page. */
  finishSignIn(name: string): Promise<ConnectionResult>;
  cancelSignIn(name: string): Promise<ConnectionResult>;
  test(name: string): Promise<ConnectionResult>;
  /** Accept the tools the user saw; `reads` run without asking. */
  review(name: string, seen: Record<string, string>, reads: string[]): Promise<ConnectionResult>;
  remove(name: string): Promise<ConnectionResult>;
  /** Forget the saved sign-in of a service that is not connected. */
  signOut(name: string): Promise<ConnectionResult>;
}

export interface MemoryResponse {
  path: string;
  entries: MemoryEntry[];
  raw: string;
  added?: boolean;
  cleared?: number;
}

export type VerificationStatus = "idle" | "running" | "passed" | "failed" | "unchecked";

export interface VerificationSummary {
  status: VerificationStatus;
  detail: string;
}

export interface PendingDiffItem {
  id: string;
  toolCallId: string;
  title: string;
  path: string;
  oldText: string;
  newText: string;
  applied: boolean;
}

export interface SuperTicket {
  ticket_id: string;
  parent_input_id: string;
  title: string;
  goal: string;
  kind: string;
  state: string;
  depends_on: string[];
  scope_globs: string[];
  risk_level: string;
  branch: string;
  verification_summary: string;
  blocked_reason: string;
  attempts: number;
  created_at: string;
  updated_at: string;
  /** Free-form ledger data; `verification_reason: "unverified"` marks an unchecked change. */
  metadata?: Record<string, unknown>;
}

export interface SuperInboxItem {
  item_id: string;
  kind: string;
  ticket_ids: string[];
  summary: string;
  detail: string;
  options: string[];
  resolved: boolean;
  resolution: string;
  created_at: string;
}

export interface SuperStateSummary {
  total: number;
  admitted: number;
  dispatched: number;
  verifying?: number;
  ready_for_review: number;
  /** Ready tickets that no verify command checked. */
  unverified?: number;
  integrated: number;
  blocked: number;
  conflict?: number;
  failed: number;
  cancelled?: number;
  unresolved_inbox: number;
}

export interface SuperDispatchState {
  running: boolean;
  provider?: string;
  model?: string;
  verify_command?: string;
  started_at?: number;
  finished_at?: number | null;
  error?: string;
  result?: {
    ready_for_review: string[];
    integrated: string[];
    blocked: string[];
    failed: string[];
  } | null;
}

export interface SuperDispatchOptions {
  provider?: string;
  model?: string;
  verifyCommand?: string;
}

export type SuperAdmissionMode = "guarded" | "strict" | "auto";

export interface SuperStateResponse {
  ledger_dir: string;
  tickets: SuperTicket[];
  inbox: SuperInboxItem[];
  summary: SuperStateSummary;
  /** Admitted tickets whose dependencies are done, so Run tickets can start them now. */
  runnable_ids?: string[];
  dispatch?: SuperDispatchState;
  /** `super_agent.verify_command` from config; a run uses it when Studio sends none. */
  configured_verify_command?: string;
  /** False when the server held back the input, for example because it reads as a question. */
  routed?: boolean;
  suggestion?: "agent";
  message?: string;
  input_id?: string;
  admitted_ids?: string[];
  blocked_ids?: string[];
  integrated_ids?: string[];
  transitioned_ids?: string[];
}

export interface SuperTicketDiffFile {
  path: string;
  oldText: string;
  newText: string;
}

export interface SuperTicketDiffResponse {
  ticket_id: string;
  branch: string;
  verification_summary: string;
  files: SuperTicketDiffFile[];
  patch: string;
}

/** Where a Super-Agent thread is: queued, working, waiting on you, or finished. */
export type ThreadStatus =
  | "queued"
  | "running"
  | "checking"
  | "needs_you"
  | "ready"
  | "answered"
  | "conflict"
  | "merged"
  | "failed"
  | "cancelled";

/** One Super-Agent thread: an isolated worker run, as the threads list shows it. */
/** An approved change spec a thread is held to, and how the thread did against it. */
export interface ThreadSpec {
  title: string;
  /** The approved digest. */
  digest: string;
  /** False until the spec's checks ran. */
  checked: boolean;
  /** Ids of the checks that passed, and of those that failed. */
  passed: string[];
  failed: string[];
  pending: string[];
  /** Frozen check files the worker edited. The approved versions were used. */
  edited: string[];
  /** Checks no command decides: a person does them. */
  by_hand: { id: string; requirement: string }[];
}

export interface SuperThread {
  id: string;
  title: string;
  status: ThreadStatus;
  state: string;
  kind: string;
  /** Ready, and the check command passed. */
  checked: boolean;
  /** Ready, but no check command ran to its end. */
  unchecked: boolean;
  /** Unchecked because its check was stopped at the time limit. */
  check_timed_out?: boolean;
  /** The worker found nothing to change, so the thread ended without a merge. */
  no_change?: boolean;
  /** Check result, failure reason, or why it waits. */
  detail: string;
  /** Problems the worker reported on its last run, such as a check it could not run. */
  problems?: { kind: string; detail: string }[];
  /** It stopped without a download it wanted, and the folder's thread network is off. */
  lacked_network?: boolean;
  /** The approved spec the thread is held to, and how its checks did. */
  spec?: ThreadSpec | null;
  /** What the worker is doing now, while it runs. */
  current_step: string;
  /** How long that step has run and whether it still moves, in words. */
  step_progress?: string;
  /** The last lines the running command printed. */
  step_output?: string;
  steps: number;
  attempts: number;
  branch: string;
  created_at: string;
  updated_at: string;
  started_at: number | null;
  finished_at: number | null;
  /** Messages waiting for the current attempt to end. */
  queued_notes: number;
  /** A worker is attached to this thread right now, or it is merging. */
  live: boolean;
  /** Its change can be shown, also after it merged. */
  has_diff?: boolean;
  /** Why the last merge did not happen, or a note about the merge. */
  integration?: ThreadIntegration | null;
  /** Why Merge would wait right now (your own uncommitted changes), or empty. */
  merge_blocked?: string;
  /** The pull request opened for this thread's branch, if any. */
  pr_url?: string;
  /** The pull request on GitHub: open, closed, or merged. */
  pr_state?: string;
  /** How a merged thread reached you: merged (git merge), applied (uncommitted edits), pr_merged. */
  landed?: string;
  /** Its pull request merged on GitHub and your branch does not have it yet. */
  needs_pull?: boolean;
  /** The swarm this thread is a member of, if any. */
  swarm_id?: string;
  /** The Super-Agent chat that started the thread; empty for older threads (#741). */
  chat_id?: string;
  /** For a failed thread: what went wrong and how to recover. */
  error?: ThreadError | null;
  /** The running worker asks to reach these hosts and waits for your answer (ADR-055). */
  host_request?: ThreadHostRequest | null;
  /** It waits because your branch is behind its remote: update first, or start anyway. */
  behind?: { branch: string; upstream: string; count: number } | null;
  /** Its last run failed, and an earlier run's finished work can be used instead. */
  earlier_result?: boolean;
  /** Its check failed and its change is kept, so only the check can run again. */
  can_recheck?: boolean;
  /** It is queued for the folder's token budget; letting it run starts it now. */
  waits_for_budget?: boolean;
  tokens?: number;
  cost_usd?: number;
}

/** A running thread's request to reach named hosts until its run ends. */
export interface ThreadHostRequest {
  id: string;
  hosts: string[];
  reason: string;
  asked_at: number;
  /** When the request counts as declined if nobody answers, in epoch seconds. */
  expires_at: number;
}

/** A failed thread's error, explained, with the recovery actions it offers. */
export interface ThreadError {
  code: string;
  title: string;
  cause: string;
  actions: { id: string; label: string }[];
  detail?: string;
}

export interface ThreadActivity {
  at: number;
  /** `blocked`: something outside the thread, such as your own edits, held it up. */
  kind: "step" | "state" | "error" | "blocked";
  text: string;
}

export interface ThreadConversationRow {
  role: "user" | "assistant" | "tool" | "step";
  text: string;
}

export interface SuperThreadDetail extends SuperThread {
  goal: string;
  follow_ups: string[];
  pending_notes: string[];
  verification_summary: string;
  /** The end of a failed check's output. */
  check_output?: string;
  blocked_reason: string;
  activity: ThreadActivity[];
  conversation: ThreadConversationRow[];
}

export interface ThreadSettings {
  /** Check command set in Studio; null uses the configured one. */
  verify_command: string | null;
  configured_verify_command: string;
  effective_verify_command: string;
  provider: string;
  model: string;
  /** What happens to a thread's committed branch: you choose, it merges, or a PR opens. */
  on_ready: OnReady;
  configured_on_ready: OnReady;
  /** What threads' sandboxes may reach: nothing, or package registries only. */
  network?: ThreadNetwork;
  configured_network?: ThreadNetwork;
}

export type OnReady = "ask" | "apply" | "merge" | "pull_request";

export type ThreadNetwork = "off" | "registries";

/** Why an integrate call did not merge, or a note about a merge that did. */
export interface ThreadIntegration {
  /**
   * `dirty`: your uncommitted changes block the merge. `conflict`: Apply found your
   * edits on the same lines. `error`: the merge or pull request failed. `sign_in`:
   * the pull request needs a GitHub sign-in first.
   */
  status: "dirty" | "conflict" | "error" | "sign_in";
  detail: string;
  files: string[];
  sign_in?: GitHubSignInOffer;
}

/** What a thread's pull request says. */
export interface PullRequestText {
  title: string;
  body: string;
}

/** The ways to sign in to GitHub for a pull request. */
export interface GitHubSignInOffer {
  repo: string;
  /** GitHub's page to create a token, with the permissions filled in. */
  token_url: string;
  token_help: string;
  /** The GitHub CLI on this computer is signed in, so its sign-in can be used. */
  gh: boolean;
}

export type GitHubSignInChoice = { source: "gh" } | { source: "token"; token: string };

/** Where a swarm is in its lifecycle (RFC-007). */
export type SwarmState =
  | "awaiting_approval"
  | "running"
  | "selecting"
  | "ready"
  | "integrated"
  | "cancelled"
  | "failed";

/** One member lane of a swarm. `status` is the member thread's status, or `planned`. */
export interface SwarmMemberRow {
  title: string;
  role: string;
  provider: string;
  model: string;
  thread_id: string;
  status: ThreadStatus | "planned";
  detail: string;
  tokens: number;
  cost_usd: number;
  /** Split swarms: titles of the parts this one builds on. */
  depends_on?: string[];
  /** Split swarms: whether this part is merged onto the swarm branch. */
  merged?: boolean;
  /** Split swarms: restarts on the swarm branch after a merge conflict. */
  restarts?: number;
  /** Split swarms: the command that checks this part alone; empty means unchecked until the whole goal. */
  check_command?: string;
}

/** A group of threads on one goal, under one cost and time cap. */
export interface SuperSwarm {
  id: string;
  title: string;
  goal: string;
  pattern: string;
  state: SwarmState;
  /** Why it is in this state; a failed swarm lists each member's outcome, one per line. */
  detail: string;
  caps: { members: number; max_cost_usd: number; max_minutes: number; max_tokens: number | null; stop_after_ready: number | null };
  usage: { tokens: number; cost_usd: number; elapsed_seconds: number };
  members: SwarmMemberRow[];
  counts: Partial<Record<ThreadStatus | "planned", number>>;
  /** The member chosen for merging, once there is one. */
  selection: { thread_id?: string; title?: string; by?: string; reason?: string };
  /** How a best-of-N swarm chooses: judge recommends and user picks, user alone, or judge alone. */
  select?: "judge_then_user" | "user" | "auto";
  /** The judge's selection record, once it compared the ready members (RFC-007). */
  judgment?: SwarmJudgment;
  /** Whether the judge is comparing the ready members now. */
  judging?: boolean;
  /** Split swarms: the branch that collects every part. */
  branch?: string;
  /** Review swarms: the reviewers' claims and each checker's verdict. Hypothesis swarms: each verdict. */
  report?: SwarmReport;
  /** Split swarms: the whole-goal check on the swarm branch. */
  check?: { status?: "passed" | "failed" | "unchecked"; summary?: string; command?: string };
  created_at: string;
  started_at: string;
  finished_at: string;
  live: boolean;
}

/** One claim a review swarm's reviewer made, with its checker's verdict. */
export interface SwarmClaim {
  id: number;
  title: string;
  file: string;
  line: number | null;
  detail: string;
  lenses?: string[];
  verdict: "holds" | "refuted" | "unclear" | "unchecked" | "pending";
  reason?: string;
}

/** One hypothesis an investigator tested, with its verdict and evidence. */
export interface SwarmHypothesis {
  title: string;
  hypothesis: string;
  thread_id: string;
  /** "ok", or "failed" / "unreadable" when the investigator gave no verdict. */
  status: string;
  verdict: "supported" | "rejected" | "inconclusive";
  evidence: string;
  fix: string;
}

/** A review or hypothesis swarm's result. */
export interface SwarmReport {
  claims?: SwarmClaim[];
  hypotheses?: SwarmHypothesis[];
  supported?: number;
  reviewers?: { title: string; lens: string; status: string; claims: number }[];
  kept?: number;
  refuted?: number;
}

/** The judge's recommendation among ready best-of-N members. */
export interface SwarmJudgment {
  /** Thread id of the recommended member; empty when the judge could not recommend one. */
  recommended: string;
  title?: string;
  /** The winner's weakest pairwise score, 0 to 1. */
  confidence?: number;
  /** Which policies answered, for example "decision_model" or "llm". */
  policies?: string[];
  reason?: string;
  error?: string;
}

/** A ready best-of-N member the user can choose, with what it changed. */
export interface SwarmCandidate {
  thread_id: string;
  title: string;
  provider: string;
  model: string;
  branch: string;
  checked: boolean;
  check_summary: string;
  diff: { files: number; insertions: number; deletions: number } | null;
  /** The worker's last message, shortened. */
  note: string;
  tokens: number;
  cost_usd: number;
  chosen: boolean;
  /** Whether the judge recommends this member. */
  recommended?: boolean;
}

export interface SwarmsResponse {
  /** Whether swarms are on in this folder: Studio's choice, else `super_agent.swarms_enabled`. */
  enabled: boolean;
  swarms: SuperSwarm[];
}

export interface SwarmDetailResponse {
  swarm: SuperSwarm;
  candidates: SwarmCandidate[];
}

/** How threads can land in the open folder. */
export interface ThreadFolder {
  /** The folder is a git repository. */
  git: boolean;
  /** `github` for a GitHub `origin`, `other` for another origin, empty for none. */
  remote: string;
  branch: string;
  /** Without git: what the threads' private copy leaves out, at most 50 names. */
  skipped?: string[];
  skipped_count?: number;
  /** Without git: folders that are repositories; threads get their files, not their history. At most 50 names. */
  repositories?: string[];
  repositories_count?: number;
  /** Without git: too many files to copy, so threads cannot start here. */
  too_big?: boolean;
}

/** The last time several threads were applied to your files together. */
export interface ThreadBatch {
  state: "working" | "done" | "failed";
  /** One sentence: the step it is on, or how it ended. */
  detail: string;
  /** The end of the check's output, when the combined change failed it. */
  output: string;
  check_failed: boolean;
  thread_ids: string[];
  applied: string[];
  /** Threads that clashed and now resolve it in their own copy. */
  resolving: string[];
  /** Changes with every batch and undo. */
  stamp: number;
  can_undo: boolean;
}

/** A ticket a Needs you item is about; `thread` when Studio shows it as a thread. */
export interface InboxTicket {
  id: string;
  title: string;
  state: string;
  thread: boolean;
}

/** One decision the Super-Agent waits on the user for (#564). */
export interface InboxEntry {
  item_id: string;
  kind: "approval" | "clarification" | "budget" | "conflict" | "review_bundle" | "input_check" | string;
  summary: string;
  detail: string;
  options: string[];
  created_at: string;
  tickets: InboxTicket[];
  /** Approval, review or question (#842). */
  group?: "approval" | "review" | "question";
  /** Who answers for it; empty means anyone. */
  owners?: string[];
  /** Whether it is for you; null when Studio does not know who you are. */
  mine?: boolean | null;
  /** False when your role or your limit does not let you answer it (#876). */
  can_answer?: boolean;
  /** False when your role does not let you set who it is for. */
  can_assign?: boolean;
  /** Who assigned it by hand, if anyone. */
  assigned_by?: string;
}

/** The result of work that came from an issue, as a comment you can post on it (#843). */
export interface IssueReport {
  input_id: string;
  repo: string;
  number: number;
  url: string;
  title: string;
  status: string;
  /** The exact comment, in Markdown. */
  body: string;
  /** Identifies this text: only the text you read is posted. */
  digest: string;
  /** It replaces the comment posted before. */
  updates: boolean;
  /** False for an invited person: it is posted from the owner's GitHub account. */
  can_post: boolean;
}

export interface ThreadsResponse {
  threads: SuperThread[];
  counts: Partial<Record<ThreadStatus, number>>;
  /** Decisions the Super-Agent waits on that no thread card asks for. */
  inbox?: InboxEntry[];
  /** Results you can post on their issues. */
  issue_reports?: IssueReport[];
  settings: ThreadSettings;
  folder?: ThreadFolder;
  batch?: ThreadBatch | null;
  /** What a pull said it did. */
  summary?: string;
  /** The thread an action changed. */
  thread?: SuperThread & { outcome?: string };
}

export interface FolderEntry {
  name: string;
  path: string;
}

export interface FolderListing {
  path: string;
  parent: string | null;
  entries: FolderEntry[];
  truncated: boolean;
}

/** A server the agent started inside its sandbox. */
export interface PreviewPort {
  sessionId: string;
  port: number;
  /** Loopback URL once Studio forwarded the port, else null. */
  url: string | null;
}

/** A background command the agent started in its sandbox (dev server, watcher). */
export interface BackgroundProcess {
  sessionId: string;
  processId: string;
  command: string;
  running: boolean;
  exitCode: number | null;
  elapsedSeconds: number;
}

/** Servers and background commands in the agent's sandboxes. */
export interface SandboxActivity {
  ports: PreviewPort[];
  processes: BackgroundProcess[];
}

/** The tail of a background command's output. */
export interface ProcessLog {
  text: string;
  truncated: boolean;
  running: boolean;
  exitCode: number | null;
}

/** Where the key the agent uses comes from: an environment variable, the saved key file, or nowhere. */
export type ProviderKeySource = "env" | "stored" | null;

/** A provider's API key status. The bridge never sends a key, only its last four characters. */
export interface ProviderKeyStatus {
  provider: string;
  envVar: string;
  source: ProviderKeySource;
  last4: string | null;
  hasStoredKey: boolean;
  storedLast4: string | null;
  canTest: boolean;
  /** Where the company hands out keys; empty for a provider Agent Forge does not know. */
  keyUrl?: string;
  /** What to know before getting one, such as a free tier. */
  keyNote?: string;
}

export interface ProviderKeyCheck {
  ok: boolean;
  message: string;
}

export interface ProviderKeysResponse {
  providers: ProviderKeyStatus[];
  storePath: string;
}

export interface ProviderKeyResult {
  status: ProviderKeyStatus;
  check: ProviderKeyCheck | null;
}

/** Whether Docker has a sandbox image, and how Studio's build of it is going. */
export interface SandboxImageStatus {
  image: string;
  present: boolean;
  /** True when agent-forge ships a Dockerfile for this image. */
  buildable: boolean;
  /** True when the image was built from an older Dockerfile than this version ships. */
  stale?: boolean;
  /** How the last finished attempt got the image: pulled from the registry or built here. */
  source?: "pull" | "build" | "";
  state: "idle" | "building" | "done" | "failed";
  step: number;
  totalSteps: number;
  /** The build step running now, such as "RUN apt-get update". */
  current: string;
  error: string;
  /** The last lines of build output. */
  log: string[];
  elapsedSeconds: number | null;
}

/** Report and build the sandbox images agent-forge ships. */
export interface SandboxImageClient {
  getSandboxImage(image: string): Promise<SandboxImageStatus>;
  buildSandboxImage(image: string): Promise<SandboxImageStatus>;
}

/** A command run again from the verification panel. */
export interface RerunResult {
  command: string;
  exitCode: number;
  output: string;
  durationMs: number;
}

/** A project folder, open in Studio or used recently. */
export interface ProjectEntry {
  root: string;
  name: string;
  /** Studio's own folder, for conversations without a project. */
  scratch?: boolean;
  /** The conversation this project showed last, also before a restart. */
  session?: string;
}

/** `GET /workspace/projects`: open projects and recently used folders. */
export interface ProjectsResponse {
  projects: ProjectEntry[];
  /** The project opened last, used by requests that name none. */
  defaultProject: string | null;
  recent: ProjectEntry[];
}

/** Outcome of signing in again after the bridge dropped. */
export type ReauthResult = "ok" | "unreachable" | "rejected";

export interface WorkspaceTransport {
  connectWithToken(bearerToken: string): Promise<void>;
  /** Sign in as the person an invite link is for. The link works once. */
  redeemInvite?(inviteToken: string): Promise<void>;
  /** Reconnect with an existing session cookie; resolves false when there is none. */
  resumeSession?(): Promise<boolean>;
  /**
   * Sign in again after the bridge dropped: the session cookie first, then the
   * token this page connected with (kept in memory only). "unreachable" means
   * the bridge is still down; "rejected" means it no longer knows this browser.
   */
  reauthenticate?(): Promise<ReauthResult>;
  /** False once the bridge stopped knowing this browser, true once it signed in again. */
  onSignInChange?(listener: (signedIn: boolean) => void): () => void;
  logout(): Promise<void>;
  /** Push file changes from disk until the returned function is called. */
  watchWorkspace?(onChange: (change: WorkspaceChange) => void): () => void;
  getWorkspaceRoot?(): string;
  /** Folder the picker starts from: the open workspace, else where Studio was launched. */
  getSuggestedWorkspace?(): string;
  /** List the subfolders of a host folder (absolute path; empty for the suggested folder). */
  browseFolders?(path?: string): Promise<FolderListing>;
  /** Open a host folder as the workspace, creating it first when `create` is true. */
  openWorkspace?(path: string, create?: boolean): Promise<string>;
  /** Open the folder for conversations without a project, and return its root. */
  openScratch?(): Promise<string>;
  /** Open projects and recent folders (multi-project bridges only). */
  listProjects?(): Promise<ProjectsResponse>;
  /** Tell the bridge which conversation this project shows, so a restart opens it again. */
  projectShown?(sessionId: string, active: boolean): Promise<void>;
  /** Close an open project; its agents stop once their turn ends. */
  closeProject?(root: string): Promise<ProjectsResponse>;
  /** A client for the open project `root` that shares this one's sign-in. */
  forProject?(root: string): WorkspaceTransport;
  /** A client like this one whose files, terminal and threads are those of `folder`, one conversation's own folder. */
  forFolder?(folder: string): WorkspaceTransport;
  /** The project this client works in, or "" when it is not tied to one. */
  getProject?(): string;
  /** WebSocket URL of this client's terminal. */
  terminalUrl?(): string;
  listTree(path?: string, maxDepth?: number): Promise<TreeEntry[]>;
  /** Definitions in the folder's source files, for the @ picker. */
  listSymbols?(): Promise<{ symbols: WorkspaceSymbol[]; truncated: boolean }>;
  readFile(path: string): Promise<WorkspaceFile>;
  /** URL that loads a workspace image (for the Markdown preview), authenticated by cookie. */
  imageUrl?(path: string): string;
  writeFile(path: string, content: string): Promise<{ path: string; size: number; mtime_ns: number }>;
  getGitStatus(): Promise<GitStatusResponse>;
  getGitDiff(path?: string, staged?: boolean): Promise<GitDiffResponse>;
  listExtensions?(): Promise<ExtensionsResponse>;
  /** The user's connections to services; absent when the bridge has none. */
  connections?: ConnectionsApi;
  listMemory?(): Promise<MemoryResponse>;
  addMemory?(text: string, category?: string): Promise<MemoryResponse>;
  removeMemory?(entryId: string): Promise<MemoryResponse>;
  clearMemory?(): Promise<MemoryResponse>;
  getSuperState?(): Promise<SuperStateResponse>;
  routeSuperInput?(
    rawText: string,
    admissionMode?: SuperAdmissionMode,
    allowQuestion?: boolean,
  ): Promise<SuperStateResponse>;
  dispatchSuperTickets?(options?: SuperDispatchOptions): Promise<SuperStateResponse>;
  cancelSuperTicket?(ticketId: string): Promise<SuperStateResponse>;
  resolveSuperInbox?(
    itemId: string,
    decision: "approve" | "reject",
    note?: string,
  ): Promise<SuperStateResponse>;
  /** Integrate checked ready tickets, or exactly `ticketIds` (which may be unchecked). */
  integrateSuperReady?(
    strategy?: "merge" | "rebase",
    ticketIds?: string[],
  ): Promise<SuperStateResponse>;
  getSuperTicketDiff?(ticketId: string): Promise<SuperTicketDiffResponse>;
  /** Super-Agent threads of the open folder, with counts and settings. */
  listThreads?(): Promise<ThreadsResponse>;
  getThread?(threadId: string): Promise<SuperThreadDetail>;
  messageThread?(threadId: string, text: string): Promise<ThreadsResponse>;
  /** Remove a message that still waits for the thread, before it is delivered. */
  withdrawMessage?(threadId: string, text: string): Promise<ThreadsResponse>;
  approveThread?(threadId: string): Promise<ThreadsResponse>;
  /** Allow or decline a running thread's request to reach named hosts. */
  answerHostRequest?(threadId: string, allow: boolean, requestId: string): Promise<ThreadsResponse>;
  /** Answer a Needs you item; approving a review bundle merges its tickets. */
  resolveInboxItem?(itemId: string, decision: "approve" | "reject"): Promise<ThreadsResponse>;
  /** Set who owns a Needs you item; no name gives it back to anyone (#876). */
  assignInboxItem?(itemId: string, owners: string[]): Promise<ThreadsResponse>;
  /** Start a thread that fixes a failed whole check, and close the item. */
  fixInboxItem?(itemId: string): Promise<ThreadsResponse>;
  /** Post the comment you read on its issue, or leave it out. */
  answerIssueReport?(inputId: string, digest: string, post: boolean): Promise<ThreadsResponse>;
  cancelThread?(threadId: string): Promise<ThreadsResponse>;
  /** Start a failed or stopped thread again as a new thread, on the current model. */
  /** `fresh` starts over instead of continuing a run a limit stopped. */
  retryThread?(threadId: string, options?: { model?: string; fresh?: boolean }): Promise<ThreadsResponse>;
  integrateThread?(threadId: string): Promise<ThreadsResponse>;
  /** Push the thread's branch and open a pull request into the current branch. */
  openThreadPullRequest?(threadId: string, text?: PullRequestText): Promise<ThreadsResponse>;
  /** What the pull request would say, to read and change first. */
  getPullRequestText?(threadId: string): Promise<PullRequestText>;
  /** Sign in to GitHub the way the user chose, then open the pull request. */
  signInAndOpenPullRequest?(threadId: string, choice: GitHubSignInChoice): Promise<ThreadsResponse>;
  /** Apply a thread's change, or some of its files, to your files as uncommitted edits. */
  applyThread?(threadId: string, paths?: string[], markers?: boolean): Promise<ThreadsResponse>;
  resolveThread?(threadId: string): Promise<ThreadsResponse>;
  /** Go back to the finished work a failed rerun would have replaced. */
  useEarlierResult?(threadId: string): Promise<ThreadsResponse>;
  /** Run only the failed check again, on the change the thread kept. */
  recheckThread?(threadId: string): Promise<ThreadsResponse>;
  /** Apply several finished threads together; `batch` in the answer says how it goes. */
  applyThreads?(threadIds: string[], skipCheck?: boolean): Promise<ThreadsResponse>;
  /** Take the last applied threads out of your files again. */
  undoApplyThreads?(): Promise<ThreadsResponse>;
  /** Check open pull requests on GitHub. */
  refreshThreadPullRequests?(): Promise<ThreadsResponse>;
  /** Ask the branch's remote for newer commits, then read the git status. */
  checkGitRemote?(): Promise<GitStatusResponse>;
  getMergedChanges?(): Promise<MergedChangesResponse>;
  /** This month's cost, requests to people and rollbacks. */
  getFactoryReport?(): Promise<FactoryReportResponse>;
  /** Fast-forward your branch from its remote. Threads that wait for it start. */
  pullBranch?(): Promise<ThreadsResponse>;
  /** Turn a plain folder into a git repository with a first commit. */
  makeGitRepository?(): Promise<ThreadsResponse>;
  updateThreadSettings?(settings: {
    verifyCommand: string | null;
    onReady?: OnReady;
    network?: ThreadNetwork;
  }): Promise<ThreadsResponse>;
  /** Swarms of the open folder (RFC-007). */
  listSwarms?(): Promise<SwarmsResponse>;
  /** Turn swarms on or off for the open folder. */
  setSwarmsEnabled?(enabled: boolean): Promise<SwarmsResponse>;
  getSwarm?(swarmId: string): Promise<SwarmDetailResponse>;
  selectSwarmMember?(swarmId: string, threadId: string): Promise<SwarmDetailResponse>;
  integrateSwarm?(swarmId: string): Promise<SwarmDetailResponse>;
  cancelSwarm?(swarmId: string): Promise<SwarmDetailResponse>;
  /** Ports that servers in the agent's sandbox listen on. */
  listPreviewPorts?(): Promise<PreviewPort[]>;
  /** Forward a sandbox port to a loopback URL the browser can open. */
  forwardPreviewPort?(port: number, sessionId?: string): Promise<string>;
  /** Ports plus the background commands that run in the agent's sandboxes. */
  listSandboxActivity?(): Promise<SandboxActivity>;
  /** Tail of a background command's output; does not affect what the agent reads. */
  readProcessLog?(sessionId: string, processId: string): Promise<ProcessLog>;
  /** Stop a background command and its children. */
  stopProcess?(sessionId: string, processId: string): Promise<void>;
  /** Stop whatever listens on a sandbox port. */
  stopPreviewPort?(port: number, sessionId?: string): Promise<void>;
  /** Pane layout saved on the bridge for the open folder; `null` when none is saved. */
  getLayout?(): Promise<StudioLayout | null>;
  saveLayout?(layout: StudioLayout): Promise<void>;
  /** Which providers have an API key, masked. */
  listProviderKeys?(): Promise<ProviderKeysResponse>;
  /** Save a key on the bridge host; the bridge tests it first unless `verify` is false. */
  saveProviderKey?(provider: string, key: string, verify?: boolean): Promise<ProviderKeyResult>;
  /** Test the key the agent would use now. */
  testProviderKey?(provider: string): Promise<ProviderKeyResult>;
  /** Delete the saved key; an environment variable still applies. */
  removeProviderKey?(provider: string): Promise<ProviderKeyResult>;
  /** Whether Docker has a bundled sandbox image, and its build progress. */
  getSandboxImage?(image: string): Promise<SandboxImageStatus>;
  /** Build a bundled sandbox image on the bridge host. */
  buildSandboxImage?(image: string): Promise<SandboxImageStatus>;
  /** Run a command again in the session's sandbox and return its output. */
  rerunCommand?(sessionId: string, command: string): Promise<RerunResult>;
}

/** How a Markdown tab shows: source only, source beside a live preview, or preview only. */
export type MarkdownViewMode = "edit" | "split" | "preview";

/** Pane sizes and focus mode, saved per folder on the bridge host. */
export interface StudioLayout {
  /** File pane width beside the agent, percent of the row (20 to 70). */
  editorWidth: number;
  /** Explorer width in px (160 to 480). */
  explorerWidth: number;
  explorerCollapsed: boolean;
  /** Open-thread pane width beside the Super-Agent chat, percent of the split (25 to 75). */
  threadPaneWidth?: number;
  /** `agent`: the conversation is primary. `editor`: files get the room. */
  focus: "agent" | "editor";
  /** Colour theme; "system" follows the OS. */
  theme: ThemePreference;
  /** Activity bar shows labels beside its icons. Shared by every folder, like the theme. */
  activityExpanded: boolean;
  /** Activity bar is hidden; the top bar's first button brings it back. Shared by every folder. */
  activityHidden?: boolean;
  /** Browser notifications when a turn ends or needs the user. Shared by every folder. */
  notifications?: boolean;
}

export const DEFAULT_LAYOUT: StudioLayout = {
  editorWidth: 40,
  explorerWidth: 240,
  explorerCollapsed: false,
  focus: "agent",
  theme: "system",
  activityExpanded: false,
};
