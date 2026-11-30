import {
  useMemo,
  useRef,
  useState,
  type ClipboardEvent,
  type DragEvent,
  type KeyboardEvent,
} from "react";
import type { TimelineEntry } from "../hooks/useAcpSession";
import type {
  ACPConnectionState,
  AvailableCommand,
  DiffToolCallContent,
  PermissionRequest,
  PlanEntry,
  SessionConfigOption,
  SessionInfo,
} from "../types/acp";
import { ApprovalDialog } from "./ApprovalDialog";
import { SafeMarkdown } from "./SafeMarkdown";
import { ToolCallCard, type ToolCallEntry } from "./ToolCallCard";
import {
  MAX_PROMPT_IMAGES,
  SUPPORTED_IMAGE_TYPES,
  fileToPromptImage,
  imageDataUrl,
  imageFilesFrom,
  type PromptImage,
} from "../utils/promptImages";

interface AgentPanelProps {
  connected: boolean;
  connectionState: ACPConnectionState;
  sessions: SessionInfo[];
  activeSessionId: string | null;
  configOptions: SessionConfigOption[];
  availableCommands: AvailableCommand[];
  planEntries: PlanEntry[];
  timeline: TimelineEntry[];
  pendingPermission: PermissionRequest | null;
  promptRunning: boolean;
  agentError: string;
  /** True when the agent advertised ACP `promptCapabilities.image`. */
  imageInputSupported?: boolean;
  onDismissError: () => void;
  onSelectSession: (sessionId: string) => void;
  onNewSession: () => void;
  onChangeConfig: (configId: string, value: string) => void;
  onSendPrompt: (text: string, images: PromptImage[]) => void;
  onCancelTurn: () => void;
  onRespondPermission: (requestId: number, optionId: string) => void;
  onOpenLocation: (path: string, line: number | null) => void;
  onReviewDiff?: (diff: DiffToolCallContent, entry: ToolCallEntry) => void;
}

export function AgentPanel({
  connected,
  connectionState,
  sessions,
  activeSessionId,
  configOptions,
  availableCommands,
  planEntries,
  timeline,
  pendingPermission,
  promptRunning,
  agentError,
  imageInputSupported = false,
  onDismissError,
  onSelectSession,
  onNewSession,
  onChangeConfig,
  onSendPrompt,
  onCancelTurn,
  onRespondPermission,
  onOpenLocation,
  onReviewDiff,
}: AgentPanelProps) {
  const [draft, setDraft] = useState("");
  const [selectedCmdIndex, setSelectedCmdIndex] = useState(0);
  const [menuDismissed, setMenuDismissed] = useState(false);
  const [attachments, setAttachments] = useState<PromptImage[]>([]);
  const [attachError, setAttachError] = useState("");
  const [dragActive, setDragActive] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const composerEnabled = connected && Boolean(activeSessionId);

  const slashPrefix = useMemo(() => {
    const match = /^\/([^\s]*)$/.exec(draft);
    return match ? match[1].toLowerCase() : null;
  }, [draft]);

  const matchingCommands = useMemo(() => {
    if (slashPrefix === null || menuDismissed) {
      return [];
    }
    return availableCommands.filter((cmd) => cmd.name.toLowerCase().startsWith(slashPrefix));
  }, [availableCommands, menuDismissed, slashPrefix]);

  function applyCommand(cmd: AvailableCommand): void {
    setDraft(`/${cmd.name} `);
    setSelectedCmdIndex(0);
    setMenuDismissed(false);
  }

  async function addImageFiles(files: File[]): Promise<void> {
    if (files.length === 0) {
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
    if (files.length > room) {
      errors.push(`Only ${MAX_PROMPT_IMAGES} images fit in one message.`);
    }
    const added: PromptImage[] = [];
    for (const file of files.slice(0, room)) {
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

  function removeAttachment(id: string): void {
    setAttachments((prev) => prev.filter((img) => img.id !== id));
    setAttachError("");
  }

  function handlePaste(ev: ClipboardEvent<HTMLTextAreaElement>): void {
    const files = imageFilesFrom(ev.clipboardData);
    if (files.length === 0) {
      return;
    }
    // Keep any text that came with the image (for example, from a document).
    if (!ev.clipboardData.getData("text/plain")) {
      ev.preventDefault();
    }
    void addImageFiles(files);
  }

  function handleDragOver(ev: DragEvent<HTMLDivElement>): void {
    if (!composerEnabled || !Array.from(ev.dataTransfer?.types ?? []).includes("Files")) {
      return;
    }
    ev.preventDefault();
    setDragActive(true);
  }

  function handleDrop(ev: DragEvent<HTMLDivElement>): void {
    setDragActive(false);
    if (!composerEnabled) {
      return;
    }
    const files = imageFilesFrom(ev.dataTransfer);
    if (files.length === 0) {
      return;
    }
    ev.preventDefault();
    void addImageFiles(files);
  }

  function handleSend(): void {
    const trimmed = draft.trim();
    if ((!trimmed && attachments.length === 0) || !activeSessionId || promptRunning) {
      return;
    }
    const images = attachments;
    setDraft("");
    setAttachments([]);
    setAttachError("");
    setSelectedCmdIndex(0);
    setMenuDismissed(false);
    onSendPrompt(trimmed, images);
  }

  function handleComposerKeyDown(ev: KeyboardEvent<HTMLTextAreaElement>): void {
    if (matchingCommands.length > 0) {
      const clampedIndex = Math.min(selectedCmdIndex, matchingCommands.length - 1);
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        setSelectedCmdIndex((clampedIndex + 1) % matchingCommands.length);
        return;
      }
      if (ev.key === "ArrowUp") {
        ev.preventDefault();
        setSelectedCmdIndex(
          (clampedIndex - 1 + matchingCommands.length) % matchingCommands.length,
        );
        return;
      }
      if (ev.key === "Tab" || (ev.key === "Enter" && !ev.shiftKey && slashPrefix !== null)) {
        ev.preventDefault();
        applyCommand(matchingCommands[clampedIndex]);
        return;
      }
      if (ev.key === "Escape") {
        ev.preventDefault();
        setMenuDismissed(true);
        return;
      }
    }

    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      handleSend();
    }
  }

  return (
    <aside className="studio-agent-slot" aria-label="ACP Agent Panel">
      <div className="agent-panel-header">
        <span>Agent (ACP)</span>
        <span className={`agent-conn-pill state-${connectionState}`}>
          {promptRunning ? "running" : connectionState}
        </span>
      </div>

      {agentError ? (
        <div className="agent-error-banner" role="alert">
          <span>{agentError}</span>
          <button type="button" className="btn-secondary" onClick={onDismissError}>
            Dismiss
          </button>
        </div>
      ) : null}

      <div className="agent-session-bar">
        <label htmlFor="acp-session-select" className="sr-only">
          ACP Session
        </label>
        <select
          id="acp-session-select"
          className="agent-select"
          value={activeSessionId ?? ""}
          disabled={!connected || promptRunning}
          onChange={(ev) => onSelectSession(ev.target.value)}
        >
          {!activeSessionId ? <option value="">No active session</option> : null}
          {activeSessionId && !sessions.some((s) => s.sessionId === activeSessionId) ? (
            <option value={activeSessionId}>{activeSessionId}</option>
          ) : null}
          {sessions.map((sess) => (
            <option key={sess.sessionId} value={sess.sessionId}>
              {sess.title || sess.sessionId}
            </option>
          ))}
        </select>
        <button
          type="button"
          className="btn-secondary"
          disabled={!connected || promptRunning}
          onClick={onNewSession}
        >
          New
        </button>
      </div>

      {configOptions.length > 0 ? (
        <div className="agent-config-grid">
          {configOptions.map((opt) => (
            <label key={opt.id} className="agent-config-item">
              <span className="agent-config-label">{opt.name}</span>
              <select
                aria-label={opt.name}
                className="agent-select"
                value={opt.currentValue}
                disabled={!activeSessionId || promptRunning}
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
        </div>
      ) : null}

      {planEntries.length > 0 ? (
        <div className="agent-plan-box" aria-label="Execution Plan">
          <div className="tool-section-label">Plan</div>
          <ul className="agent-plan-list">
            {planEntries.map((step, idx) => (
              <li key={`${step.content}-${idx}`} className={`plan-item plan-${step.status}`}>
                <span className="plan-status-tag">{step.status}</span>
                <span>{step.content}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <div className="agent-timeline">
        {timeline.length === 0 ? (
          <div className="empty-hint">
            {connected
              ? "Ask the agent to inspect or edit files, or type / for commands."
              : "Connect to the ACP bridge to start a coding session."}
          </div>
        ) : (
          timeline.map((entry) => {
            if (entry.kind === "user") {
              return (
                <div key={entry.id} className="timeline-msg timeline-user">
                  <div className="timeline-role">You</div>
                  {entry.images && entry.images.length > 0 ? (
                    <div className="timeline-images">
                      {entry.images.map((img, idx) => (
                        <img
                          key={`${entry.id}-img-${idx}`}
                          className="timeline-image"
                          src={imageDataUrl(img)}
                          alt={`Attached image ${idx + 1}`}
                        />
                      ))}
                    </div>
                  ) : null}
                  {entry.text ? <div className="timeline-plain">{entry.text}</div> : null}
                </div>
              );
            }
            if (entry.kind === "assistant") {
              return (
                <div key={entry.id} className="timeline-msg timeline-assistant">
                  <div className="timeline-role">Agent</div>
                  <SafeMarkdown text={entry.text} />
                </div>
              );
            }
            if (entry.kind === "thought") {
              return (
                <details key={entry.id} className="timeline-thought">
                  <summary>Agent reasoning note</summary>
                  <div className="timeline-plain">{entry.text}</div>
                </details>
              );
            }
            return (
              <ToolCallCard
                key={entry.id}
                entry={entry}
                onOpenLocation={onOpenLocation}
                onReviewDiff={onReviewDiff}
              />
            );
          })
        )}
      </div>

      {pendingPermission ? (
        <ApprovalDialog request={pendingPermission} onRespond={onRespondPermission} />
      ) : null}

      <div
        className={`agent-composer-wrap${dragActive ? " is-drag-active" : ""}`}
        onDragOver={handleDragOver}
        onDragLeave={() => setDragActive(false)}
        onDrop={handleDrop}
      >
        {matchingCommands.length > 0 ? (
          <div className="slash-menu" role="listbox" aria-label="Slash commands">
            {matchingCommands.map((cmd, idx) => {
              const selected = idx === Math.min(selectedCmdIndex, matchingCommands.length - 1);
              return (
                <button
                  key={cmd.name}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  className={`slash-item${selected ? " is-selected" : ""}`}
                  onClick={() => applyCommand(cmd)}
                >
                  <span className="slash-name">
                    /{cmd.name}
                    {cmd.input?.hint ? ` ${cmd.input.hint}` : ""}
                  </span>
                  <span className="slash-desc">{cmd.description}</span>
                </button>
              );
            })}
          </div>
        ) : null}

        {attachments.length > 0 ? (
          <ul className="composer-attachments" aria-label="Attached images">
            {attachments.map((img) => (
              <li key={img.id} className="composer-attachment">
                <img src={imageDataUrl(img)} alt={img.name} />
                <button
                  type="button"
                  className="composer-attachment-remove"
                  aria-label={`Remove ${img.name}`}
                  onClick={() => removeAttachment(img.id)}
                >
                  ×
                </button>
              </li>
            ))}
          </ul>
        ) : null}

        {attachError ? (
          <div className="composer-attach-error" role="alert">
            {attachError}
          </div>
        ) : null}

        <label htmlFor="agent-prompt-input" className="sr-only">
          Agent prompt
        </label>
        <textarea
          id="agent-prompt-input"
          className="agent-composer-input"
          rows={3}
          placeholder={
            activeSessionId
              ? imageInputSupported
                ? "Ask Agent Forge... (Enter to send, / for commands, paste or drop images)"
                : "Ask Agent Forge... (Enter to send, / for commands)"
              : "Connect to start a session"
          }
          value={draft}
          disabled={!connected || !activeSessionId}
          onChange={(ev) => {
            setDraft(ev.target.value);
            setMenuDismissed(false);
            setSelectedCmdIndex(0);
          }}
          onKeyDown={handleComposerKeyDown}
          onPaste={handlePaste}
        />

        <div className="agent-composer-actions">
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
                  const files = Array.from(ev.target.files ?? []);
                  ev.target.value = "";
                  void addImageFiles(files);
                }}
              />
              <button
                type="button"
                className="btn-secondary composer-attach-btn"
                disabled={!composerEnabled || attachments.length >= MAX_PROMPT_IMAGES}
                onClick={() => fileInputRef.current?.click()}
              >
                Attach image
              </button>
            </>
          ) : null}
          {promptRunning ? (
            <button type="button" className="btn-danger" onClick={onCancelTurn}>
              Stop
            </button>
          ) : null}
          <button
            type="button"
            className="btn-primary"
            disabled={
              !connected ||
              !activeSessionId ||
              promptRunning ||
              (!draft.trim() && attachments.length === 0)
            }
            onClick={handleSend}
          >
            Send
          </button>
        </div>
      </div>
    </aside>
  );
}
