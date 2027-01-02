import { ExternalLink, KeyRound, Lock } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { DialogHeader } from "./DialogHeader";
import type { ProviderKeyCheck, ProviderKeyStatus } from "../types/workspace";

const PROVIDER_LABELS: Record<string, string> = {
  anthropic: "Anthropic",
  openai: "OpenAI",
  gemini: "Google Gemini",
  openrouter: "OpenRouter",
  deepseek: "DeepSeek",
  mistral: "Mistral AI",
  moonshot: "Moonshot AI (Kimi)",
};

export function providerLabel(provider: string): string {
  return PROVIDER_LABELS[provider] ?? provider;
}

interface ApiKeysDialogProps {
  open: boolean;
  providers: ProviderKeyStatus[];
  storePath: string;
  /** Provider to open the key form for, such as the one the prompt box is missing. */
  focusProvider?: string;
  onSave: (provider: string, key: string) => Promise<ProviderKeyCheck | null>;
  onTest: (provider: string) => Promise<ProviderKeyCheck | null>;
  onRemove: (provider: string) => Promise<void>;
  onClose: () => void;
}

interface RowNote {
  ok: boolean;
  text: string;
}

function describe(status: ProviderKeyStatus): string {
  if (status.source === "env") {
    const tail = status.last4 ? ` (ends ${status.last4})` : "";
    return `Using ${status.envVar} from the environment${tail}.`;
  }
  if (status.source === "stored") {
    return status.storedLast4 ? `Saved key, ends ${status.storedLast4}.` : "Saved key.";
  }
  return "";
}

function pill(status: ProviderKeyStatus): string {
  if (status.source === "env") {
    return "From environment";
  }
  if (status.source === "stored") {
    return "Saved";
  }
  return "";
}

/**
 * Add, test, replace and remove provider API keys. Keys go to the bridge, which
 * saves them in an owner-only file on its host; the page never keeps them.
 */
export function ApiKeysDialog({
  open,
  providers,
  storePath,
  focusProvider,
  onSave,
  onTest,
  onRemove,
  onClose,
}: ApiKeysDialogProps) {
  const [editing, setEditing] = useState<string | null>(null);
  const [draftKey, setDraftKey] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [notes, setNotes] = useState<Record<string, RowNote>>({});
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (open) {
      setNotes({});
      setDraftKey("");
      const target = providers.find((p) => p.provider === focusProvider);
      setEditing(target && target.source === null ? target.provider : null);
    } else {
      setDraftKey("");
      setEditing(null);
    }
    // Only reset when the dialog opens or the target changes, not on every status refresh.
  }, [open, focusProvider]);

  useEffect(() => {
    if (editing) {
      inputRef.current?.focus();
    }
  }, [editing]);

  useEffect(() => {
    if (!open) {
      return undefined;
    }
    const onKey = (ev: KeyboardEvent): void => {
      if (ev.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) {
    return null;
  }

  async function run(provider: string, action: () => Promise<RowNote | null>): Promise<void> {
    setBusy(provider);
    try {
      const note = await action();
      setNotes((prev) => {
        const next = { ...prev };
        if (note) {
          next[provider] = note;
        } else {
          delete next[provider];
        }
        return next;
      });
    } catch (err) {
      const text = err instanceof Error ? err.message : "Request failed.";
      setNotes((prev) => ({ ...prev, [provider]: { ok: false, text } }));
    } finally {
      setBusy(null);
    }
  }

  function handleSave(event: FormEvent<HTMLFormElement>, provider: string): void {
    event.preventDefault();
    const key = draftKey.trim();
    if (!key) {
      return;
    }
    void run(provider, async () => {
      const check = await onSave(provider, key);
      setDraftKey("");
      setEditing(null);
      return { ok: true, text: check ? `Saved. ${check.message}` : "Saved." };
    });
  }

  return (
    <div className="dialog-backdrop" role="presentation" onClick={onClose}>
      <section
        className="dialog api-keys-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="api-keys-title"
        onClick={(ev) => ev.stopPropagation()}
      >
        <DialogHeader
          titleId="api-keys-title"
          title="API keys"
          icon={KeyRound}
          onClose={onClose}
          closeLabel="Close API keys"
        />

        <div className="dialog-body">
        <p className="dialog-notice">
          <Lock size={14} aria-hidden="true" className="dialog-notice-icon" />
          <span>
            Keys are saved on the computer running Studio, in a file only your user can read.
            An environment variable, when set, always wins over a saved key.
          </span>
        </p>

        <ul className="api-keys-list" aria-label="Providers">
          {providers.map((status) => {
            const isEditing = editing === status.provider;
            const isBusy = busy === status.provider;
            const note = notes[status.provider];
            const badge = pill(status);
            const needsKey = status.source === null && status.provider === focusProvider;
            return (
              <li
                key={status.provider}
                className={needsKey ? "api-keys-row is-needed" : "api-keys-row"}
                data-provider={status.provider}
              >
                <div className="api-keys-summary">
                  <div className="api-keys-name">
                    <strong>{providerLabel(status.provider)}</strong>
                    {badge ? (
                      <span className="api-keys-pill is-set">
                        <span className="api-keys-dot" aria-hidden="true" />
                        {badge}
                      </span>
                    ) : null}
                  </div>
                  <div className="api-keys-actions">
                    {status.source && status.canTest ? (
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={isBusy}
                        onClick={() =>
                          void run(status.provider, async () => {
                            const check = await onTest(status.provider);
                            return check ? { ok: check.ok, text: check.message } : null;
                          })
                        }
                      >
                        Test
                      </button>
                    ) : null}
                    {!isEditing ? (
                      <button
                        type="button"
                        className={status.source ? "btn-secondary" : "btn-primary"}
                        disabled={isBusy}
                        onClick={() => {
                          setDraftKey("");
                          setEditing(status.provider);
                        }}
                      >
                        {status.hasStoredKey ? "Replace" : "Add key"}
                      </button>
                    ) : null}
                    {status.hasStoredKey ? (
                      <button
                        type="button"
                        className="btn-quiet is-danger"
                        disabled={isBusy}
                        onClick={() =>
                          void run(status.provider, async () => {
                            await onRemove(status.provider);
                            return { ok: true, text: "Saved key removed." };
                          })
                        }
                      >
                        Remove
                      </button>
                    ) : null}
                  </div>
                </div>
                <div className="api-keys-detail">
                  {status.source === null && status.keyUrl ? (
                    <span className="api-keys-status">
                      <a href={status.keyUrl} target="_blank" rel="noreferrer" className="api-keys-get">
                        Get a key <ExternalLink size={12} aria-hidden="true" />
                      </a>
                      {status.keyNote ? ` ${status.keyNote}` : null}
                    </span>
                  ) : (
                    <span className="api-keys-status">{describe(status)}</span>
                  )}
                  <span className="api-keys-env">{status.envVar}</span>
                </div>
                {status.source === "env" && status.hasStoredKey ? (
                  <span className="api-keys-status">
                    Saved key (ends {status.storedLast4 ?? "…"}) is ignored while the variable is set.
                  </span>
                ) : null}
                {isEditing ? (
                  <form className="dialog-row" onSubmit={(ev) => handleSave(ev, status.provider)}>
                    <label htmlFor={`api-key-${status.provider}`} className="sr-only">
                      {providerLabel(status.provider)} API key
                    </label>
                    <input
                      id={`api-key-${status.provider}`}
                      ref={inputRef}
                      type="password"
                      className="token-input workspace-picker-path"
                      value={draftKey}
                      onChange={(ev) => setDraftKey(ev.target.value)}
                      placeholder={`Paste your ${providerLabel(status.provider)} key`}
                      autoComplete="off"
                      spellCheck={false}
                      data-1p-ignore
                      data-lpignore="true"
                    />
                    <button type="submit" className="btn-primary" disabled={isBusy || !draftKey.trim()}>
                      {isBusy ? "Checking..." : "Save"}
                    </button>
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={isBusy}
                      onClick={() => {
                        setDraftKey("");
                        setEditing(null);
                      }}
                    >
                      Cancel
                    </button>
                  </form>
                ) : null}
                {note ? (
                  <div
                    className={note.ok ? "api-keys-note is-ok" : "api-keys-note is-error"}
                    role={note.ok ? "status" : "alert"}
                  >
                    {note.text}
                  </div>
                ) : null}
              </li>
            );
          })}
        </ul>

        </div>

        <footer className="dialog-footer">
          <span className="dialog-footer-meta" title={storePath}>
            Saved in {storePath || "the Studio key file"}
          </span>
          <button type="button" className="btn-primary" onClick={onClose}>
            Done
          </button>
        </footer>
      </section>
    </div>
  );
}
