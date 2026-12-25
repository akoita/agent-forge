export interface ImplementationInfo {
  name: string;
  version: string;
  title?: string | null;
}

/** An inline image sent as an ACP `image` prompt block. */
export interface PromptImageInput {
  mimeType: string;
  /** Base64 payload without the `data:` prefix. */
  data: string;
}

export interface InitializeResult {
  protocolVersion: number;
  agentCapabilities: Record<string, unknown>;
  agentInfo?: ImplementationInfo | null;
  authMethods?: Array<{ id: string; name: string; description?: string | null }>;
  /** `person` is set when this connection acts for someone the owner invited. */
  _meta?: { agentForge?: { person?: { name: string; role: string } } } | null;
}

export interface SessionInfo {
  sessionId: string;
  cwd: string;
  title?: string | null;
  updatedAt?: string | null;
  _meta?: {
    provider?: string;
    model?: string;
    turnCount?: number;
    /** "supervisor" for a Super-Agent chat, "agent" (or absent) for a coding chat. */
    role?: SessionRole;
    /** How the latest turn ended; empty before the first turn. */
    outcome?: SessionOutcome | "";
    /** The session this one was forked from. */
    forkedFrom?: string | null;
    /** The branch of the session's own worktree, while it has one. */
    worktreeBranch?: string | null;
    /** Put away: listed apart, and never reopened by itself. */
    archived?: boolean;
  };
}

/** How a session's latest turn ended, as the bridge records it. */
export type SessionOutcome = "verified" | "failed" | "done" | "stopped";

export interface ForkResult {
  sessionId: string;
  title: string;
  turnsKept: number;
  /** `restored`: the folder went back to that turn. `unchanged`: it already matched. `kept`: not touched. */
  code: "restored" | "unchanged" | "kept";
  restored: string[];
  deleted: string[];
  undoCheckpointId: string | null;
}

export type SessionRole = "agent" | "supervisor";

export interface SessionListResult {
  sessions: SessionInfo[];
  nextCursor?: string | null;
}

export interface SessionMode {
  id: string;
  name: string;
  description?: string | null;
}

export interface SessionModeState {
  availableModes: SessionMode[];
  currentModeId: string;
}

/** What the bridge knows about a model choice; prices are USD per million tokens. */
export interface ModelDetails {
  /** Who made the model. */
  company: string;
  /** Whose API serves it, which a gateway makes differ from the company. */
  provider: string;
  inputPerMillion?: number;
  outputPerMillion?: number;
}

export interface SessionConfigSelectOption {
  value: string;
  name: string;
  description?: string | null;
  _meta?: { agentForge?: ModelDetails };
}

export interface SessionConfigOption {
  id: string;
  name: string;
  description?: string | null;
  category?: string | null;
  type: "select";
  currentValue: string;
  options: SessionConfigSelectOption[];
}

/** A session's own git worktree (#345). */
export interface SessionWorktreeInfo {
  branch: string;
  path: string;
}

export interface SessionNewResult {
  sessionId: string;
  modes?: SessionModeState | null;
  configOptions: SessionConfigOption[];
  _meta?: { cwd?: string; agentForge?: { worktree?: SessionWorktreeInfo | null } };
}

export interface SessionLoadResult {
  modes?: SessionModeState | null;
  configOptions: SessionConfigOption[];
  _meta?: {
    cwd?: string;
    agentForge?: { worktree?: SessionWorktreeInfo | null; stream?: SessionStream };
  };
}

/** Where a session's shared event stream stands when it is opened. */
export interface SessionStream {
  epoch: string;
  seq: number;
  /** This connection's name in presence notices. */
  connectionId?: string;
  /** Another connection's turn is running now. */
  turnRunning?: boolean;
}

/** Another connection started a turn of a session this one follows, or it ended. */
export interface TurnNotice {
  sessionId: string;
  state: "started" | "ended";
  stopReason?: string;
  _meta?: Record<string, unknown>;
}
export const TURN_NOTIFICATION = "_agentforge/session/turn";

/** Who follows a session and who drives it, as the bridge tells every connection. */
export interface PresenceNotice {
  sessionId: string;
  /** `role` is owner, collaborator or viewer, as the bridge knows each sign-in. */
  participants: { id: string; name: string; driving: boolean; role?: string }[];
  /** Connection whose messages the session takes; null when that one left. */
  driver: string | null;
}
export const PRESENCE_NOTIFICATION = "_agentforge/session/presence";
export type ACPPresenceListener = (notice: PresenceNotice) => void;

/** What the open chat shows about the other windows and people in it. */
export interface SessionPresence {
  /** Connections in the session besides this one. */
  others: number;
  /** This window's messages are taken. */
  driving: boolean;
  /** Somebody else drives; false when the seat is free. */
  taken: boolean;
  /** The others, as "name (role)", for people the owner invited. */
  who?: string[];
  /** This window's own role, when the bridge said it. */
  role?: string;
}
/** What a viewer reads where a message would be typed. */
export const WATCHING_NOTE = "You are watching. A viewer cannot send messages.";
export type ACPTurnListener = (notice: TurnNotice) => void;

/** Where a conversation carries on after it moved into a project. */
export interface SessionMoveResult {
  sessionId: string;
  cwd: string;
  /** Files copied into the project. */
  files: string[];
}

/** What merging a worktree session into the checked-out branch did. */
export interface SessionMergeResult {
  status: "merged" | "no_changes" | "dirty" | "conflict" | "error";
  branch: string;
  targetBranch: string;
  detail: string;
  files: string[];
  revision?: string | null;
}

/** One turn of a session with its receipt, when the bridge kept it. */
export interface SessionTurnReceipt {
  turn: number;
  prompt: string;
  receipt: TurnReceipt | null;
}

export interface SessionPromptResult {
  stopReason: "end_turn" | "max_tokens" | "max_turn_requests" | "refusal" | "cancelled";
  _meta?: {
    runId?: string;
    runState?: string;
    /** End-of-turn receipt, sent when the turn called a tool; error card data when it failed. */
    agentForge?: {
      receipt?: unknown;
      error?: unknown;
      network?: unknown;
      autoGrants?: unknown;
      approvals?: unknown;
      protectedChanges?: unknown;
      sandbox?: unknown;
    };
  };
}

/** Files one command left, kept outside the project until the user answers. */
export interface HeldFiles {
  id: string;
  paths: string[];
  /** All files held, when `paths` lists only the first ones. */
  count: number;
  /** A whole Git repository, with its commits. */
  repository?: boolean;
}

export type HeldFilesAction = "keep" | "remove";

/** What held files hold, as text that is safe to show. */
export interface HeldFilesContent {
  paths: string[];
  content: Record<string, string>;
  /** What was left out, such as the end of a long file. */
  notShown: string[];
}

/** What a turn changed, ran, verified and cost, derived from its run journal. */
export interface TurnReceipt {
  runId: string;
  files: { path: string; added: number; removed: number; edits: number }[];
  commands: { command: string; exitCode: number; durationMs: number }[];
  /** `sandbox` names the sandbox that ran the check; absent when not recorded. */
  verification: { command: string; passed: boolean; exitCode: number | null; reason: string; sandbox?: string } | null;
  tokens: { prompt: number; completion: number; total: number };
  costUsd: number;
  durationSeconds: number;
  toolCalls: number;
  state: string;
  /** Git hooks, git config or editor files the turn created or changed. */
  protectedChanges: string[];
  /** New files of that kind that Agent Forge moved out of the project, waiting for an answer. */
  heldFiles?: HeldFiles[];
  /** Files that should be held but could not be moved. */
  stuckFiles?: string[];
  /** Other new hidden files and folders at the top of the project. */
  hiddenFiles?: string[];
  /** Each plan step's check in this turn (#346). */
  planChecks: PlanCheckRow[];
  /** Where the turn's commands ran, such as "OS sandbox (bubblewrap)" (ADR-039). */
  sandbox?: string;
  /** Problems the agent reported with its task or environment (#506). */
  problems?: { kind: string; detail: string }[];
  /** The model declined a request and the turn moved to the refusal fallback model. */
  modelFallback?: { from: string; to: string };
  /** Who answered the turn's approvals in a shared chat, and how. */
  approvals?: { name: string; role: string; decision: string; category: string }[];
}

/** Whether a plan step's check passed in a turn: it must have run to count. */
export type PlanCheckResult = "met" | "failed" | "not_run";

export interface PlanCheckRow {
  id: string;
  title: string;
  check: string;
  status: PlanEntry["status"];
  result: PlanCheckResult;
  /** Marked completed although its check has not passed. */
  unproven: boolean;
}

export interface PlanComment {
  id: string;
  text: string;
  at: string;
  /** The agent has read it; it can no longer be removed. */
  delivered: boolean;
}

export interface PlanStep {
  id: string;
  title: string;
  /** Shell command whose success proves the step is done; may be empty. */
  check: string;
  status: PlanEntry["status"];
  comments: PlanComment[];
  lastCheck?: { result: PlanCheckResult; turn: number; exitCode: number };
}

/** The session's plan document, from `_agentforge/plan/*` and plan updates (#346). */
export interface PlanDocument {
  steps: PlanStep[];
  revision: number;
  /** The revision the agent last saw; a higher `revision` means unsent edits. */
  agentRevision: number;
}

/** A step as the user edits it: no id means a new step. */
export interface PlanStepEdit {
  id?: string;
  title: string;
  check: string;
}

/** Result of the `_agentforge/check_model` request: does the session's model answer? */
export interface ModelCheckResult {
  provider: string;
  model: string;
  status: "ok" | "error";
  /** Error card data (`code`, `title`, `cause`, `actions`, ...), when the check failed. */
  error?: unknown;
}

/** Studio's view of the current model: being checked, ready, or failing with a card. */
export type ModelHealth =
  | { status: "unknown" }
  | { status: "checking"; model: string }
  | { status: "ok"; model: string }
  | { status: "error"; model: string; error: AgentErrorInfo };

/** Extension request that checks the session's model with a minimal call. */
export const CHECK_MODEL_METHOD = "_agentforge/check_model";
/** Report the session's sandbox network, or turn it off (RFC-008). */
export const NETWORK_METHOD = "_agentforge/network";

/** What the session's sandbox can reach right now. */
export interface NetworkStatus {
  /** "off", "registries", "allowlist", "open" or "legacy-open". */
  mode: string;
  hosts: string[];
  /** Requests the proxy let through. */
  requests: number;
  /** Hosts the proxy refused. */
  blocked: string[];
  /** The access-level rule that opened the network without asking, if any. */
  grantedBy?: string;
}

/** A saved state of the workspace (ADR-034). */
export interface CheckpointInfo {
  id: string;
  sessionId: string;
  /** 1-based turn the checkpoint belongs to. */
  turn: number;
  /** `turn`: before the prompt. `edit`: after a tool call. `rewind`: before a rewind. */
  kind: "turn" | "edit" | "rewind";
  createdAt: number;
  toolCallId: string;
  label: string;
  skipped: string[];
}

/** What a rewind goes back: the files, the conversation, or both. */
export type RewindScope = "code" | "conversation" | "both";

export interface RewindResult {
  scope: RewindScope;
  checkpointId: string;
  restored?: string[];
  deleted?: string[];
  undoCheckpointId?: string | null;
  turnsKept?: number;
  /** The prompt of the first removed turn, to edit and send again. */
  prompt?: string;
}

export const RENAME_SESSION_METHOD = "_agentforge/session/rename";
export const HELD_FILES_METHOD = "_agentforge/held_files";
export const ARCHIVE_SESSION_METHOD = "_agentforge/session/archive";
export const DELETE_SESSION_METHOD = "_agentforge/session/delete";
export const MOVE_SESSION_METHOD = "_agentforge/session/move";
export const FORK_SESSION_METHOD = "_agentforge/session/fork";
export const MERGE_SESSION_METHOD = "_agentforge/session/merge";
export const SESSION_RECEIPTS_METHOD = "_agentforge/session/receipts";
export const PLAN_GET_METHOD = "_agentforge/plan/get";
export const PLAN_EDIT_METHOD = "_agentforge/plan/edit";
export const PLAN_COMMENT_METHOD = "_agentforge/plan/comment";
export const LIST_CHECKPOINTS_METHOD = "_agentforge/checkpoints/list";
export const REWIND_METHOD = "_agentforge/rewind";
export const DIFF_METHOD = "_agentforge/checkpoints/diff";
export const ACCEPT_HUNKS_METHOD = "_agentforge/hunks/accept";
export const REJECT_HUNKS_METHOD = "_agentforge/hunks/reject";
export const STAGED_METHOD = "_agentforge/staged";
export const ATTRIBUTION_METHOD = "_agentforge/attribution";
export const CLEAR_ATTRIBUTION_METHOD = "_agentforge/attribution/clear";

/** Lines `start`..`end` (1-based, inclusive) that a tool call of `turn` wrote. */
export interface AttributionRange {
  start: number;
  end: number;
  turn: number;
  toolCallId: string;
}

export interface AttributionTurn {
  turn: number;
  prompt: string;
  /** The turn's verification, when it ran one. */
  verification: { command: string; passed: boolean; reason: string } | null;
}

/** `_agentforge/attribution`: the lines of one file the agent wrote this session. */
export interface AttributionResult {
  enabled: boolean;
  ranges: AttributionRange[];
  turns: AttributionTurn[];
}

/** One displayed line of a hunk: context, removed or added. */
export interface HunkLine {
  kind: " " | "-" | "+";
  text: string;
}

/** One change the user has not reviewed yet. Line numbers are 1-based. */
export interface ChangeHunk {
  id: string;
  oldStart: number;
  oldLines: number;
  newStart: number;
  newLines: number;
  lines: HunkLine[];
}

export interface ChangedFile {
  path: string;
  status: "added" | "modified" | "deleted";
  binary: boolean;
  /** The latest turn whose tool calls changed the file; 0 when none did. */
  turn: number;
  hunks: ChangeHunk[];
}

/** `_agentforge/checkpoints/diff`: everything not reviewed since the review base. */
export interface ChangesResult {
  enabled: boolean;
  /** The agent works in a scratch copy; hunks compare the folder with the copy. */
  staged?: boolean;
  /** The folder the agent edits: the copy when staged. */
  workDir?: string;
  /** The session's own branch, when it works in a worktree (#345). */
  worktree?: { branch: string } | null;
  baseId: string | null;
  files: ChangedFile[];
  turns: { turn: number; prompt: string }[];
}

export interface HunkReviewResult {
  applied: string[];
  /** Ids that no longer match a hunk, because the file changed since it was listed. */
  stale: string[];
}

/** What an @ mention attaches to a prompt. */
export type ContextKind = "file" | "folder" | "symbol" | "selection" | "terminal" | "problems" | "changes" | "receipt";

/**
 * One piece of context attached to a prompt. Files, folders and symbols go as
 * ACP resource links; the rest carry their text, captured when attached.
 */
export interface PromptContext {
  kind: ContextKind;
  /** Short name on the chip, for example `src/app.py` or `Selection, lines 4–9`. */
  label: string;
  /** Folder-relative path for files, folders, symbols and selections. */
  path?: string;
  line?: number;
  endLine?: number;
  /** Captured text for a selection, terminal output, problems, changes or receipt. */
  text?: string;
  /** Symbol signature, or a receipt's turn number as text. */
  detail?: string;
}

/** Options for one prompt. `dryRun` runs the keyless scripted tour model. */
export interface PromptOptions {
  dryRun?: boolean;
  /** Who takes this turn, when it is not the session's own role (ADR-058). */
  role?: SessionRole;
  /** ACP content blocks sent after the text: the prompt's attached context. */
  context?: Array<Record<string, unknown>>;
}

/** A run-ending error with a title, cause and recovery actions (Agent Forge `_meta`). */
export interface AgentErrorInfo {
  code: string;
  title: string;
  cause: string;
  actions: { id: string; label: string }[];
  detail: string;
  runId?: string;
  journal?: { path: string; seq: number };
  /** The sandbox image a `sandbox_image` error names. */
  image?: string;
}

export interface TextContent {
  type: "text";
  text: string;
}

export interface ContentToolCallContent {
  type: "content";
  content: TextContent;
}

export interface DiffToolCallContent {
  type: "diff";
  path: string;
  oldText?: string | null;
  newText: string;
}

export type ToolCallContentBlock = ContentToolCallContent | DiffToolCallContent;

export interface ToolCallLocation {
  path: string;
  line?: number | null;
}

export interface PlanEntry {
  content: string;
  priority: "high" | "medium" | "low";
  status: "pending" | "in_progress" | "completed";
}

export interface AvailableCommand {
  name: string;
  description: string;
  input?: { hint: string } | null;
  /** `kind: "skill"` marks an Agent Skill offered as a command (#626). */
  _meta?: { agentForge?: { kind?: string; scope?: string } } | null;
}

export type ToolCallKind =
  | "read"
  | "edit"
  | "delete"
  | "move"
  | "search"
  | "execute"
  | "think"
  | "fetch"
  | "other";

export type ToolCallStatus = "pending" | "in_progress" | "completed" | "failed";

export type SessionUpdate =
  | {
      sessionUpdate: "user_message_chunk";
      content: TextContent;
      /** Who took the turn, when it was not the session's own role. */
      _meta?: { agentForge?: { role?: SessionRole } };
    }
  | {
      sessionUpdate: "agent_message_chunk";
      content: TextContent;
      /** On a reopened chat, Agent Forge replays the turn's receipt and error card. */
      _meta?: { agentForge?: { receipt?: unknown; error?: unknown } };
    }
  | {
      sessionUpdate: "agent_thought_chunk";
      content: TextContent;
    }
  | {
      sessionUpdate: "tool_call";
      toolCallId: string;
      title: string;
      kind: ToolCallKind;
      status: ToolCallStatus;
      rawInput?: unknown;
      locations?: ToolCallLocation[];
    }
  | {
      sessionUpdate: "tool_call_update";
      toolCallId: string;
      status?: ToolCallStatus | null;
      content?: ToolCallContentBlock[];
      locations?: ToolCallLocation[];
      rawOutput?: unknown;
      /** Agent Forge marks live output: append ``content`` instead of replacing it. */
      _meta?: { agentForge?: { outputDelta?: boolean } };
    }
  | {
      sessionUpdate: "plan";
      entries: PlanEntry[];
      /** Agent Forge sends the editable document with ids, checks and comments. */
      _meta?: { agentForge?: { plan?: PlanDocument } };
    }
  | {
      sessionUpdate: "available_commands_update";
      availableCommands: AvailableCommand[];
    }
  | {
      sessionUpdate: "current_mode_update";
      currentModeId: string;
    }
  | {
      sessionUpdate: "config_option_update";
      configOptions: SessionConfigOption[];
    }
  | {
      sessionUpdate: "session_info_update";
      title?: string | null;
    };

export interface PermissionOption {
  optionId: string;
  name: string;
  kind: "allow_once" | "allow_always" | "reject_once" | "reject_always";
}

/** Option id of "Allow commands like this"; the answer carries the edited glob. */
export const ALLOW_PATTERN_OPTION = "allow_pattern";

export interface PermissionRequest {
  requestId: number;
  sessionId: string;
  toolCall: {
    toolCallId?: string;
    title: string;
    kind: string;
    status?: string;
    rawInput?: unknown;
  };
  options: PermissionOption[];
  /** Why the approval gate asked, when the agent says (Agent Forge `_meta`). */
  policy?: PermissionPolicy;
  /** How many different people must approve; 2 for a category the owner listed. */
  approvalsNeeded?: number;
}

/** An approval card needs no answer any more: someone answered, or it ran out. */
export interface ApprovalSettled {
  sessionId: string;
  toolCallId: string;
  outcome: string;
  by: { name: string; role: string }[];
}
export const APPROVAL_NOTIFICATION = "_agentforge/session/approval";
export type ACPApprovalListener = (notice: ApprovalSettled) => void;

/** The approval rule an Agent Forge gate evaluated for a request. */
export interface PermissionPolicy {
  category: string;
  reason: string;
  rule: string;
  mode: string;
  /** Glob offered for "Allow commands like this" on shell commands. */
  suggestedPattern?: string;
  /** Private details found in text that would leave the computer. */
  privateDetails?: { label: string; text: string }[];
}

export type PermissionOutcome =
  | {
      outcome: "selected";
      optionId: string;
      _meta?: { agentForge?: { pattern?: string } };
    }
  | { outcome: "cancelled" };

export type ACPConnectionState = "disconnected" | "connecting" | "connected" | "error";

export type ACPUpdateListener = (sessionId: string, update: SessionUpdate) => void;

/** Totals and limits of the running turn, from the `_agentforge/usage` extension. */
export interface RunUsage {
  totalTokens: number;
  /** What counts against `maxTokens`: cached prompt tokens weigh a tenth. */
  budgetTokens: number;
  promptTokens: number;
  completionTokens: number;
  costUsd: number;
  elapsedSeconds: number;
  llmCalls: number;
  contextTokens: number;
  contextWindow: number | null;
  maxTokens: number | null;
  maxCostUsd: number | null;
  maxDurationSeconds: number | null;
  model: string;
}

export interface UsageReport {
  sessionId: string;
  runId: string;
  usage: RunUsage;
  /** Model choices priced below the current one, cheapest first. */
  cheaperModels: { value: string; name: string }[];
}

export type ACPUsageListener = (report: UsageReport) => void;

/** ACP extension notification carrying the live run meter. */
export const USAGE_NOTIFICATION = "_agentforge/usage";
export type ACPPermissionListener = (request: PermissionRequest) => void;
export type ACPConnectionListener = (state: ACPConnectionState, detail?: string) => void;
export type ACPReadFileHandler = (
  path: string,
  line?: number | null,
  limit?: number | null,
) => Promise<string | null> | string | null;

export interface ACPTransport {
  connect(): Promise<void>;
  disconnect(): void;
  getConnectionState(): ACPConnectionState;
  initialize(): Promise<InitializeResult>;
  listSessions(cwd?: string, cursor?: string): Promise<SessionListResult>;
  newSession(cwd: string, options?: { role?: SessionRole; worktree?: boolean }): Promise<SessionNewResult>;
  loadSession(sessionId: string, cwd?: string): Promise<SessionLoadResult>;
  sendPrompt(
    sessionId: string,
    text: string,
    images?: PromptImageInput[],
    options?: PromptOptions,
  ): Promise<SessionPromptResult>;
  /** Optional: transports without the extension never check the model. */
  checkModel?(sessionId: string): Promise<ModelCheckResult>;
  /** Optional: rename a session (Agent Forge extension). */
  renameSession?(sessionId: string, title: string): Promise<{ sessionId: string; title: string }>;
  /** Optional: put held files back in the project, or remove them for good. */
  readHeldFiles?(sessionId: string, id: string): Promise<HeldFilesContent>;
  answerHeldFiles?(sessionId: string, id: string, action: HeldFilesAction): Promise<{ id: string; paths: string[] }>;
  /** Optional: put a session away, or bring it back. */
  archiveSession?(sessionId: string, archived: boolean): Promise<{ sessionId: string; archived: boolean }>;
  /** Optional: delete a session for good, with its own folder when it has one. */
  deleteSession?(sessionId: string): Promise<{ sessionId: string }>;
  /** Optional: move a conversation without a project, and its files, into the folder `path`. */
  moveSession?(sessionId: string, path: string): Promise<SessionMoveResult>;
  /** Optional: copy a session up to `turn`, with that turn's files unless `code` is false. */
  forkSession?(sessionId: string, turn: number, code?: boolean): Promise<ForkResult>;
  /** Optional: merge a worktree session into the checked-out branch. */
  mergeSession?(sessionId: string): Promise<SessionMergeResult>;
  /** Optional: each turn's prompt and kept receipt, to compare sessions. */
  sessionReceipts?(sessionId: string): Promise<{ sessionId: string; turns: SessionTurnReceipt[] }>;
  /** Optional: the plan document of a session (#346). */
  getPlan?(sessionId: string): Promise<{ sessionId: string; plan: PlanDocument }>;
  editPlan?(sessionId: string, steps: PlanStepEdit[]): Promise<{ sessionId: string; plan: PlanDocument }>;
  commentOnPlan?(
    sessionId: string,
    stepId: string,
    change: { text: string } | { removeCommentId: string },
  ): Promise<{ sessionId: string; plan: PlanDocument }>;
  /** Optional: transports without checkpoints cannot rewind. */
  listCheckpoints?(sessionId: string): Promise<{ enabled: boolean; checkpoints: CheckpointInfo[] }>;
  rewind?(sessionId: string, checkpointId: string, scope: RewindScope): Promise<RewindResult>;
  changes?(sessionId: string): Promise<ChangesResult>;
  reviewHunks?(sessionId: string, hunkIds: string[], accept: boolean): Promise<HunkReviewResult>;
  setStaged?(sessionId: string, enabled: boolean, discard?: boolean): Promise<{ staged: boolean; workDir: string }>;
  attribution?(sessionId: string, path: string): Promise<AttributionResult>;
  clearAttribution?(sessionId: string): Promise<{ cleared: boolean }>;
  /** Optional: report the sandbox network; `mode: "off"` closes it. */
  network?(sessionId: string, mode?: "off"): Promise<NetworkStatus>;
  cancelSession(sessionId: string): void;
  setConfigOption(
    sessionId: string,
    configId: string,
    value: string,
  ): Promise<{ configOptions: SessionConfigOption[] }>;
  setMode(sessionId: string, modeId: string): Promise<void>;
  respondToPermission(requestId: number, outcome: PermissionOutcome): void;
  onSessionUpdate(listener: ACPUpdateListener): () => void;
  /** Optional: transports without the usage extension never report. */
  onUsage?(listener: ACPUsageListener): () => void;
  /** Hear when another connection starts or ends a turn of a followed session. */
  onTurn?(listener: ACPTurnListener): () => void;
  /** Hear who follows a session and who drives it. */
  onPresence?(listener: ACPPresenceListener): () => void;
  onApprovalSettled?(listener: ACPApprovalListener): () => void;
  /** Make this connection the session's driver. */
  takeOver?(sessionId: string): Promise<{ driver: string }>;
  onPermissionRequest(listener: ACPPermissionListener): () => void;
  onConnectionChange(listener: ACPConnectionListener): () => void;
  setReadFileHandler(handler: ACPReadFileHandler | null): void;
}
