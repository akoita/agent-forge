import {
  Braces,
  CircleAlert,
  FileCode,
  Folder,
  GitCompare,
  ReceiptText,
  Shield,
  ShieldAlert,
  SquareTerminal,
  TextSelect,
  X,
  type LucideIcon,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ClipboardEvent,
  type DragEvent,
  type KeyboardEvent,
  type ReactNode,
  type Ref,
} from "react";
import type { AvailableCommand, ContextKind, ModelHealth, PromptContext, SessionConfigOption, SessionRole } from "../types/acp";
import { ModelPicker } from "./ModelPicker";
import { ThreadSettingsChip } from "./ThreadSettingsLink";
import { AGENT_ROLES, TurnRoleChip, TurnRoleSwitch } from "./TurnRole";
import type { TreeEntry } from "../types/workspace";
import { contextKey, mentionDetail, rankMentions, type WorkspaceSymbol } from "../utils/mentions";
import {
  MAX_PROMPT_IMAGES,
  SUPPORTED_IMAGE_TYPES,
  fileToPromptImage,
  imageDataUrl,
  imageFilesFrom,
  type PromptImage,
} from "../utils/promptImages";

/** Imperative handle so the panel can seed or focus the composer. */
export interface ComposerHandle {
  focus(): void;
  /** Replace the draft with `text` and focus the box, caret at the end. */
  setDraft(text: string): void;
  /** Attach context as a chip and focus the box. */
  attach(context: PromptContext): void;
}

interface QueuedPrompt {
  id: string;
  text: string;
  images: PromptImage[];
  context: PromptContext[];
  role: SessionRole;
}

/** What the @ picker offers besides workspace files. */
export interface MentionProvider {
  /** Selection, terminal output, problems, changes and receipts, read when the picker opens. */
  context(): PromptContext[];
  symbols: WorkspaceSymbol[];
  /** Load symbols the first time the picker opens. */
  loadSymbols(): void;
}

const CONTEXT_ICONS: Record<ContextKind, LucideIcon> = {
  file: FileCode,
  folder: Folder,
  symbol: Braces,
  selection: TextSelect,
  terminal: SquareTerminal,
  problems: CircleAlert,
  changes: GitCompare,
  receipt: ReceiptText,
};

/** Icon for a kind of context, shared by the picker, the chips and the timeline. */
export function ContextIcon({ kind }: { kind: ContextKind }) {
  const Icon = CONTEXT_ICONS[kind];
  return <Icon size={13} strokeWidth={1.8} aria-hidden="true" />;
}

interface MenuItem {
  key: string;
  label: string;
  detail: string;
  kind?: ContextKind;
  apply: () => void;
}

export interface PromptComposerProps {
  ref?: Ref<ComposerHandle>;
  sessionId: string | null;
  enabled: boolean;
  promptRunning: boolean;
  availableCommands: AvailableCommand[];
  configOptions: SessionConfigOption[];
  /** Shown as a dot on the model chip. */
  modelHealth?: ModelHealth;
  /** Providers without an API key; the model picker marks their models. */
  keylessProviders?: ReadonlySet<string>;
  imageInputSupported: boolean;
  /** Workspace files and folders offered after "@". */
  files: TreeEntry[];
  /** Symbols and live context offered after "@"; without it, "@" offers files only. */
  mentions?: MentionProvider;
  /** Earlier prompts in this conversation, oldest first; ↑ walks back through them. */
  history: string[];
  /** Unsent drafts keyed by session id; survives switching conversations and hiding the panel. */
  draftStore?: Map<string, string>;
  onChangeConfig: (configId: string, value: string) => void;
  /** `role` is who the message was written for, also when it waited in the queue. */
  onSend: (text: string, images: PromptImage[], context: PromptContext[], role: SessionRole) => void;
  /** Who takes the next message. */
  turnRole?: SessionRole;
  /** Offers the Agent / Super-Agent switch in the toolbar. */
  onTurnRoleChange?: (role: SessionRole) => void;
  /** Offers the settings of the Super-Agent's threads in the place of the access chip, which is about your folder. */
  onOpenThreadSettings?: () => void;
  /** Replaces the Agent's hint, when it does not work in a project's folder. */
  agentHint?: string;
  onCancel: () => void;
  /** Hint in the empty prompt box when idle. */
  placeholder?: string;
  /** Takes the place of the key hints under the box, for example the usage meter. */
  footer?: ReactNode;
  /** Accessible name of the prompt box, for a page with more than one composer. */
  inputLabel?: string;
  /** DOM id of the prompt box; unique per composer on the page. */
  inputId?: string;
}

const MAX_MENU_ITEMS = 8;
/** Commands and skills: the menu scrolls, so a project's skills are not cut off after the built-ins. */
const MAX_COMMAND_ITEMS = 40;

/** Keeps the keyboard selection visible when the menu is longer than its box. */
function scrollSelectedIntoView(el: HTMLButtonElement | null): void {
  el?.scrollIntoView?.({ block: "nearest" });
}
/** Config chips appear in this order; anything else follows. */
const CHIP_ORDER = ["model", "access", "effort", "mode", "approval", "provider", "execution"];
/** Chips shown by default; the rest sit behind "More". */
const PRIMARY_CHIPS = 3;
/** Beside the Agent / Super-Agent switch, one fewer, so the row stays one row. */
const PRIMARY_CHIPS_WITH_SWITCH = 2;
/**
 * Settings the composer leaves out because another chip already sets them (#562):
 * the model chip names its provider and switches it, and Mode offers Code Mode.
 */
const COVERED_CHIPS: Record<string, string> = { provider: "model", execution_mode: "mode" };
/** Chips whose value reads on its own; the others show the setting's name first. */
const SELF_EXPLAINING_CHIPS = new Set(["model", "access"]);

/** The chips to offer: all options except those another option already covers. */
function composerChips(options: SessionConfigOption[]): SessionConfigOption[] {
  const ids = new Set(options.map((opt) => opt.id));
  return options.filter((opt) => !(opt.id in COVERED_CHIPS && ids.has(COVERED_CHIPS[opt.id])));
}

/** Tooltip naming the setting and its full current value. */
function chipTitle(option: SessionConfigOption): string {
  const current = option.options.find((choice) => choice.value === option.currentValue);
  const label = current?.name ?? option.currentValue;
  const detail = current?.description ? ` (${current.description})` : "";
  return `${option.name}: ${label}${detail}`;
}

function chipRank(option: SessionConfigOption): number {
  const key = `${option.id} ${option.name}`.toLowerCase();
  const idx = CHIP_ORDER.findIndex((name) => key.includes(name));
  return idx === -1 ? CHIP_ORDER.length : idx;
}

/** Whether a slash command is an Agent Skill, not a built-in command. */
function isSkill(cmd: AvailableCommand): boolean {
  return cmd._meta?.agentForge?.kind === "skill";
}

/** The "@query" being typed just before the caret, if any. */
function mentionAt(text: string, caret: number): { start: number; query: string } | null {
  const match = /(^|\s)@([^\s@]*)$/.exec(text.slice(0, caret));
  if (!match) {
    return null;
  }
  return { start: caret - match[2].length - 1, query: match[2] };
}

let queueSeq = 0;

export function PromptComposer({
  ref,
  sessionId,
  enabled,
  promptRunning,
  availableCommands,
  configOptions,
  modelHealth,
  keylessProviders,
  imageInputSupported,
  files,
  mentions,
  history,
  draftStore,
  onChangeConfig,
  onSend,
  onCancel,
  footer,
  turnRole = "agent",
  onTurnRoleChange,
  agentHint,
  onOpenThreadSettings,
  placeholder = "Ask Agent Forge to change, run or explain something",
  inputLabel = "Agent prompt",
  inputId = "agent-prompt-input",
}: PromptComposerProps) {
  const storeKey = sessionId ?? "";
  const [draft, setDraftState] = useState(() => draftStore?.get(storeKey) ?? "");
  const [caret, setCaret] = useState(0);
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [menuDismissed, setMenuDismissed] = useState(false);
  const [attachments, setAttachments] = useState<PromptImage[]>([]);
  const [attached, setAttached] = useState<PromptContext[]>([]);
  const [attachError, setAttachError] = useState("");
  const [dragActive, setDragActive] = useState(false);
  const [queue, setQueue] = useState<QueuedPrompt[]>([]);
  const [historyIndex, setHistoryIndex] = useState<number | null>(null);
  const [showAllChips, setShowAllChips] = useState(false);
  const savedDraftRef = useRef("");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const pendingCaretRef = useRef<number | null>(null);

  const setDraft = useCallback(
    (text: string, nextCaret?: number) => {
      setDraftState(text);
      draftStore?.set(storeKey, text);
      pendingCaretRef.current = nextCaret ?? text.length;
      setCaret(nextCaret ?? text.length);
    },
    [draftStore, storeKey],
  );

  useImperativeHandle(
    ref,
    () => ({
      focus: () => inputRef.current?.focus(),
      setDraft: (text: string) => {
        setDraft(text);
        setMenuDismissed(true);
        inputRef.current?.focus();
      },
      attach: (context: PromptContext) => {
        setAttached((prev) => (prev.some((c) => contextKey(c) === contextKey(context)) ? prev : [...prev, context]));
        inputRef.current?.focus();
      },
    }),
    [setDraft],
  );

  // Switching conversations swaps in that conversation's own draft.
  const lastKeyRef = useRef(storeKey);
  useEffect(() => {
    if (lastKeyRef.current === storeKey) {
      return;
    }
    lastKeyRef.current = storeKey;
    const restored = draftStore?.get(storeKey) ?? "";
    setDraftState(restored);
    setCaret(restored.length);
    setHistoryIndex(null);
    setQueue([]);
    setAttached([]);
  }, [draftStore, storeKey]);

  // Grow with the text, up to a cap; then scroll inside the box.
  useLayoutEffect(() => {
    const el = inputRef.current;
    if (!el) {
      return;
    }
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, Math.max(320, window.innerHeight * 0.4))}px`;
    if (pendingCaretRef.current !== null && document.activeElement === el) {
      el.setSelectionRange(pendingCaretRef.current, pendingCaretRef.current);
      pendingCaretRef.current = null;
    }
  }, [draft]);

  // Send the next queued follow-up as soon as the agent is free.
  const wasRunningRef = useRef(promptRunning);
  useEffect(() => {
    const finished = wasRunningRef.current && !promptRunning;
    wasRunningRef.current = promptRunning;
    if (!finished || queue.length === 0 || !enabled) {
      return;
    }
    const [next, ...rest] = queue;
    setQueue(rest);
    onSend(next.text, next.images, next.context, next.role);
  }, [enabled, onSend, promptRunning, queue]);

  const slashQuery = useMemo(() => {
    const match = /^\/([^\s]*)$/.exec(draft);
    return match ? match[1].toLowerCase() : null;
  }, [draft]);
  const mention = useMemo(() => mentionAt(draft, caret), [draft, caret]);
  const mentionOpen = mention !== null && !menuDismissed;
  // Read the live context once each time the picker opens, not on every keystroke.
  const [liveContext, setLiveContext] = useState<PromptContext[]>([]);
  useEffect(() => {
    if (!mentionOpen || !mentions) return;
    setLiveContext(mentions.context());
    mentions.loadSymbols();
    // Only when the picker opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mentionOpen]);

  const attach = useCallback(
    (ctx: PromptContext) => {
      if (!mention) return;
      setAttached((prev) => (prev.some((c) => contextKey(c) === contextKey(ctx)) ? prev : [...prev, ctx]));
      const before = draft.slice(0, mention.start);
      const after = draft.slice(caret).replace(/^\S*/, "");
      // Files and symbols keep a readable @name in the sentence; live context only shows as a chip.
      const named = ctx.kind === "file" || ctx.kind === "folder" || ctx.kind === "symbol";
      const inserted = named ? `@${ctx.label} ` : "";
      setDraft(`${before}${inserted}${after.replace(/^\s+/, "")}`, before.length + inserted.length);
    },
    [caret, draft, mention, setDraft],
  );

  const menuItems = useMemo<MenuItem[]>(() => {
    if (menuDismissed) {
      return [];
    }
    if (slashQuery !== null) {
      return availableCommands
        .filter((cmd) => cmd.name.toLowerCase().startsWith(slashQuery))
        .slice(0, MAX_COMMAND_ITEMS)
        .map((cmd) => ({
          key: `cmd:${cmd.name}`,
          label: `/${cmd.name}${cmd.input?.hint && !isSkill(cmd) ? ` ${cmd.input.hint}` : ""}`,
          detail: isSkill(cmd) ? `Skill · ${cmd.description}` : cmd.description,
          apply: () => setDraft(`/${cmd.name} `),
        }));
    }
    if (mention !== null) {
      const ranked = rankMentions(
        mention.query,
        mentions ? liveContext : [],
        mentions ? files : files.filter((entry) => entry.kind === "file"),
        mentions?.symbols ?? [],
        MAX_MENU_ITEMS,
      );
      return ranked.map((ctx) => ({
        key: contextKey(ctx),
        label: ctx.label,
        detail: mentionDetail(ctx),
        kind: ctx.kind,
        apply: () => attach(ctx),
      }));
    }
    return [];
  }, [attach, availableCommands, files, liveContext, mention, mentions, menuDismissed, setDraft, slashQuery]);

  const activeIndex = menuItems.length > 0 ? Math.min(selectedIndex, menuItems.length - 1) : 0;
  const menuKind = slashQuery !== null ? "Commands" : mentions ? "Add context" : "Files";

  async function addImageFiles(imageFiles: File[]): Promise<void> {
    if (imageFiles.length === 0) {
      return;
    }
    if (!imageInputSupported) {
      setAttachError("This agent does not accept images. Update the Agent Forge bridge.");
      return;
    }
    const room = MAX_PROMPT_IMAGES - attachments.length;
    if (room <= 0) {
      setAttachError(`You can attach up to ${MAX_PROMPT_IMAGES} images.`);
      return;
    }
    const errors: string[] = [];
    if (imageFiles.length > room) {
      errors.push(`Only ${MAX_PROMPT_IMAGES} images fit in one message.`);
    }
    const added: PromptImage[] = [];
    for (const file of imageFiles.slice(0, room)) {
      try {
        added.push(await fileToPromptImage(file));
      } catch (err) {
        errors.push(err instanceof Error ? err.message : "Could not read the image.");
      }
    }
    if (added.length > 0) {
      setAttachments((prev) => [...prev, ...added].slice(0, MAX_PROMPT_IMAGES));
    }
    setAttachError(errors.join(" "));
  }

  function handlePaste(ev: ClipboardEvent<HTMLTextAreaElement>): void {
    const pasted = imageFilesFrom(ev.clipboardData);
    if (pasted.length === 0) {
      return;
    }
    // Keep any text that came with the image (for example, from a document).
    if (!ev.clipboardData.getData("text/plain")) {
      ev.preventDefault();
    }
    void addImageFiles(pasted);
  }

  function handleDragOver(ev: DragEvent<HTMLDivElement>): void {
    if (!enabled || !Array.from(ev.dataTransfer?.types ?? []).includes("Files")) {
      return;
    }
    ev.preventDefault();
    setDragActive(true);
  }

  function handleDrop(ev: DragEvent<HTMLDivElement>): void {
    setDragActive(false);
    if (!enabled) {
      return;
    }
    const dropped = imageFilesFrom(ev.dataTransfer);
    if (dropped.length === 0) {
      return;
    }
    ev.preventDefault();
    void addImageFiles(dropped);
  }

  function submit(): void {
    const text = draft.trim();
    if ((!text && attachments.length === 0 && attached.length === 0) || !enabled) {
      return;
    }
    const images = attachments;
    const context = attached;
    setDraft("");
    setAttachments([]);
    setAttached([]);
    setAttachError("");
    setSelectedIndex(0);
    setMenuDismissed(false);
    setHistoryIndex(null);
    if (promptRunning) {
      queueSeq += 1;
      setQueue((prev) => [...prev, { id: `q${queueSeq}`, text, images, context, role: turnRole }]);
      return;
    }
    onSend(text, images, context, turnRole);
  }

  function editQueued(item: QueuedPrompt): void {
    setQueue((prev) => prev.filter((q) => q.id !== item.id));
    setDraft(item.text);
    setAttachments(item.images);
    setAttached(item.context);
    onTurnRoleChange?.(item.role);
    inputRef.current?.focus();
  }

  function recallHistory(direction: -1 | 1): boolean {
    if (history.length === 0) {
      return false;
    }
    if (historyIndex === null) {
      if (direction === 1) {
        return false;
      }
      savedDraftRef.current = draft;
      const idx = history.length - 1;
      setHistoryIndex(idx);
      setDraft(history[idx]);
      return true;
    }
    const next = historyIndex + direction;
    if (next < 0) {
      return true;
    }
    if (next >= history.length) {
      setHistoryIndex(null);
      setDraft(savedDraftRef.current);
      return true;
    }
    setHistoryIndex(next);
    setDraft(history[next]);
    return true;
  }

  function handleKeyDown(ev: KeyboardEvent<HTMLTextAreaElement>): void {
    if (ev.nativeEvent.isComposing) {
      return;
    }
    if (menuItems.length > 0) {
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        const step = ev.key === "ArrowDown" ? 1 : -1;
        setSelectedIndex((activeIndex + step + menuItems.length) % menuItems.length);
        return;
      }
      if (ev.key === "Tab" || (ev.key === "Enter" && !ev.shiftKey)) {
        ev.preventDefault();
        menuItems[activeIndex].apply();
        setSelectedIndex(0);
        return;
      }
      if (ev.key === "Escape") {
        ev.preventDefault();
        setMenuDismissed(true);
        return;
      }
    }

    if (ev.key === "Escape" && promptRunning) {
      ev.preventDefault();
      onCancel();
      return;
    }

    const el = ev.currentTarget;
    const atStart = el.selectionStart === 0 && el.selectionEnd === 0;
    const atEnd = el.selectionStart === draft.length;
    if (ev.key === "ArrowUp" && !ev.shiftKey && (atStart || draft === "" || historyIndex !== null)) {
      if (recallHistory(-1)) {
        ev.preventDefault();
      }
      return;
    }
    if (ev.key === "ArrowDown" && !ev.shiftKey && historyIndex !== null && atEnd) {
      if (recallHistory(1)) {
        ev.preventDefault();
      }
      return;
    }

    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      submit();
    }
  }

  const sortedChips = composerChips(configOptions).sort((a, b) => chipRank(a) - chipRank(b));
  const primaryChips = showAllChips ? sortedChips : sortedChips.slice(0, onTurnRoleChange ? PRIMARY_CHIPS_WITH_SWITCH : PRIMARY_CHIPS);
  const hiddenChips = sortedChips.length - primaryChips.length;
  // The access level is about your folder, which the Super-Agent never edits.
  const chips = turnRole === "supervisor" ? primaryChips.filter((opt) => opt.id !== "access") : primaryChips;
  const hiddenChipNames = sortedChips.slice(primaryChips.length).map((opt) => opt.name);
  const canSend = enabled && (draft.trim().length > 0 || attachments.length > 0 || attached.length > 0);

  return (
    <div
      className={`agent-composer-wrap${dragActive ? " is-drag-active" : ""}`}
      onDragOver={handleDragOver}
      onDragLeave={() => setDragActive(false)}
      onDrop={handleDrop}
    >
      {menuItems.length > 0 ? (
        <div
          className="slash-menu"
          role="listbox"
          aria-label={slashQuery !== null ? "Slash commands" : mentions ? "Context to attach" : "Workspace files"}
        >
          <div className="composer-menu-title">{menuKind}</div>
          {menuItems.map((item, idx) => (
            <button
              key={item.key}
              type="button"
              role="option"
              aria-selected={idx === activeIndex}
              ref={idx === activeIndex ? scrollSelectedIntoView : undefined}
              className={`slash-item${item.kind ? " is-context" : ""}${idx === activeIndex ? " is-selected" : ""}`}
              onMouseDown={(ev) => ev.preventDefault()}
              onClick={() => {
                item.apply();
                setSelectedIndex(0);
                inputRef.current?.focus();
              }}
            >
              <span className="slash-name">
                {item.kind ? <ContextIcon kind={item.kind} /> : null}
                {item.label}
              </span>
              {item.detail ? <span className="slash-desc">{item.detail}</span> : null}
            </button>
          ))}
        </div>
      ) : null}

      {queue.length > 0 ? (
        <ul className="composer-queue" aria-label="Queued messages">
          {queue.map((item, idx) => (
            <li key={item.id} className="composer-queued">
              <span className="composer-queued-tag">{idx === 0 ? "Next" : "Queued"}</span>
              {onTurnRoleChange ? <TurnRoleChip role={item.role} /> : null}
              <span className="composer-queued-text" title={item.text}>
                {item.text || `${item.images.length} image(s)`}
              </span>
              <button type="button" className="composer-link" onClick={() => editQueued(item)}>
                Edit
              </button>
              <button
                type="button"
                className="composer-link"
                aria-label={`Remove queued message: ${item.text}`}
                onClick={() => setQueue((prev) => prev.filter((q) => q.id !== item.id))}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      ) : null}

      <div className={`composer-box${enabled ? "" : " is-disabled"}`}>
        {attachments.length > 0 ? (
          <ul className="composer-attachments" aria-label="Attached images">
            {attachments.map((img) => (
              <li key={img.id} className="composer-attachment">
                <img src={imageDataUrl(img)} alt={img.name} />
                <button
                  type="button"
                  className="composer-attachment-remove"
                  aria-label={`Remove ${img.name}`}
                  onClick={() => {
                    setAttachments((prev) => prev.filter((a) => a.id !== img.id));
                    setAttachError("");
                  }}
                >
                  <X size={12} strokeWidth={2} aria-hidden="true" />
                </button>
              </li>
            ))}
          </ul>
        ) : null}

        {attached.length > 0 ? (
          <ul className="composer-context" aria-label="Attached context">
            {attached.map((ctx) => (
              <li key={contextKey(ctx)} className={`context-chip is-${ctx.kind}`} title={mentionDetail(ctx)}>
                <ContextIcon kind={ctx.kind} />
                <span className="context-chip-label">{ctx.label}</span>
                <button
                  type="button"
                  className="context-chip-remove"
                  aria-label={`Remove ${ctx.label}`}
                  onClick={() => setAttached((prev) => prev.filter((c) => contextKey(c) !== contextKey(ctx)))}
                >
                  <X size={11} strokeWidth={2} aria-hidden="true" />
                </button>
              </li>
            ))}
          </ul>
        ) : null}

        <label htmlFor={inputId} className="sr-only">
          {inputLabel}
        </label>
        <textarea
          id={inputId}
          ref={inputRef}
          className="agent-composer-input"
          rows={2}
          placeholder={
            enabled
              ? promptRunning
                ? "Add a follow-up; it sends when the agent finishes"
                : placeholder
              : "Connect to start a session"
          }
          value={draft}
          disabled={!enabled}
          onChange={(ev) => {
            setDraftState(ev.target.value);
            draftStore?.set(storeKey, ev.target.value);
            setCaret(ev.target.selectionStart ?? ev.target.value.length);
            setMenuDismissed(false);
            setSelectedIndex(0);
            setHistoryIndex(null);
          }}
          onSelect={(ev) => setCaret(ev.currentTarget.selectionStart ?? 0)}
          onKeyDown={handleKeyDown}
          onPaste={handlePaste}
        />

        <div className="composer-toolbar">
          <div className="composer-chips">
            {onTurnRoleChange ? (
              <TurnRoleSwitch role={turnRole} disabled={!enabled} onChange={onTurnRoleChange} />
            ) : null}
            {chips.map((opt) => opt.id === "model" ? (
              <ModelPicker
                key={opt.id}
                option={opt}
                title={chipTitle(opt)}
                health={modelHealth}
                keylessProviders={keylessProviders}
                disabled={!enabled || promptRunning}
                onChange={(value) => onChangeConfig(opt.id, value)}
              />
            ) : (
              <label
                key={opt.id}
                className={`composer-chip composer-chip-setting${opt.id === "access" ? " composer-chip-access" : ""}${
                  opt.id === "access" && opt.currentValue === "full" ? " is-warning" : ""
                }${SELF_EXPLAINING_CHIPS.has(opt.id) ? "" : " composer-chip-named"}`}
                title={chipTitle(opt)}
              >
                {SELF_EXPLAINING_CHIPS.has(opt.id) ? (
                  <span className="sr-only">{opt.name}</span>
                ) : (
                  <span className="composer-chip-name" aria-hidden="true">
                    {opt.name}
                  </span>
                )}
                {opt.id === "access" ? (
                  <span className="composer-chip-icon" aria-hidden="true">
                    {opt.currentValue === "full" ? (
                      <ShieldAlert size={12} strokeWidth={1.8} />
                    ) : (
                      <Shield size={12} strokeWidth={1.8} />
                    )}
                  </span>
                ) : null}
                <select
                  aria-label={opt.name}
                  value={opt.currentValue}
                  disabled={!enabled || promptRunning}
                  onChange={(ev) => onChangeConfig(opt.id, ev.target.value)}
                >
                  {opt.options.map((choice) => (
                    <option key={choice.value} value={choice.value}>
                      {choice.name}
                    </option>
                  ))}
                </select>
              </label>
            ))}
            {onOpenThreadSettings ? <ThreadSettingsChip onOpen={onOpenThreadSettings} /> : null}
            {hiddenChips > 0 || showAllChips ? (
              <button
                type="button"
                className="composer-chip-more"
                aria-expanded={showAllChips}
                title={
                  showAllChips
                    ? "Show fewer settings"
                    : `Show more settings: ${hiddenChipNames.join(", ")}`
                }
                onClick={() => setShowAllChips((prev) => !prev)}
              >
                {showAllChips ? "Fewer" : `${hiddenChips} more`}
              </button>
            ) : null}
          </div>
          <div className="composer-actions">
            {imageInputSupported ? (
              <>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept={SUPPORTED_IMAGE_TYPES.join(",")}
                  multiple
                  hidden
                  data-testid="agent-image-input"
                  onChange={(ev) => {
                    const picked = Array.from(ev.target.files ?? []);
                    ev.target.value = "";
                    void addImageFiles(picked);
                  }}
                />
                <button
                  type="button"
                  className="composer-icon-btn"
                  aria-label="Attach image"
                  title="Attach image (or paste or drop one)"
                  disabled={!enabled || attachments.length >= MAX_PROMPT_IMAGES}
                  onClick={() => fileInputRef.current?.click()}
                >
                  <svg viewBox="0 0 16 16" width="18" height="18" aria-hidden="true">
                    <path
                      d="M10.5 4.5 5.3 9.7a1.4 1.4 0 0 0 2 2l5.4-5.4a2.8 2.8 0 0 0-4-4L3.3 7.7a4.2 4.2 0 0 0 6 6L13 10"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="1.4"
                      strokeLinecap="round"
                    />
                  </svg>
                </button>
              </>
            ) : null}
            {promptRunning ? (
              <button
                type="button"
                className="btn-danger composer-stop"
                title="Stop the agent (Esc)"
                onClick={onCancel}
              >
                Stop
              </button>
            ) : null}
            <button
              type="button"
              className="btn-primary composer-send"
              disabled={!canSend}
              title={promptRunning ? "Queue this message (Enter)" : "Send (Enter)"}
              onClick={submit}
            >
              {promptRunning ? "Queue" : "Send"}
            </button>
          </div>
        </div>
      </div>

      {attachError ? (
        <div className="composer-attach-error" role="alert">
          {attachError}
        </div>
      ) : null}

      {footer ?? (
        <div className="composer-hints" aria-hidden="true">
          {onTurnRoleChange ? <span className="composer-role-hint">{(turnRole === "agent" && agentHint) || AGENT_ROLES[turnRole].hint}</span> : null}
          <span>
            <kbd>↵</kbd> send
          </span>
          <span>
            <kbd>⇧↵</kbd> new line
          </span>
          <span>
            <kbd>@</kbd> {mentions ? "context" : "file"}
          </span>
          <span>
            <kbd>/</kbd> command
          </span>
          <span>
            <kbd>↑</kbd> history
          </span>
          {promptRunning ? (
            <span>
              <kbd>Esc</kbd> stop
            </span>
          ) : null}
        </div>
      )}
    </div>
  );
}
