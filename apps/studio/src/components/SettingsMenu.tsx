import { Check, Settings } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useDesktopUpdate } from "../state/desktopUpdates";
import { formatChord, type StudioAction } from "../utils/actions";

interface SettingsMenuProps {
  /** Registry actions by id; the menu shows the ones it knows and that exist. */
  actions: Map<string, StudioAction>;
  /** The rail shows labels beside its icons. */
  expanded: boolean;
}

/** Preferences and account actions, in the order the menu shows them. */
const ITEMS: { id: string; label: string; danger?: boolean }[] = [
  { id: "settings.apiKeys", label: "API keys…" },
  { id: "help.shortcuts", label: "Keyboard shortcuts" },
  { id: "session.disconnect", label: "Disconnect", danger: true },
];

/** The installed app's version and updates; nothing in a browser. */
function UpdateItems() {
  const desktop = useDesktopUpdate();
  if (!desktop) return null;
  const { state, updates } = desktop;
  const busy = state.checking || !["none", "available"].includes(state.phase);
  const result = state.checking
    ? "Checking…"
    : state.version
      ? `${state.version} is out`
      : state.lastCheck === "failed"
        ? "No answer"
        : state.lastCheck === "ok"
          ? "Up to date"
          : "";
  return (
    <div role="group" aria-label="Updates">
      <div className="settings-menu-title">Version {state.current}</div>
      <button
        type="button"
        role="menuitemcheckbox"
        aria-checked={state.automatic}
        className="settings-menu-item"
        title="Ask GitHub for a newer release at every start and once a day"
        onClick={() => void updates.setAutomatic(!state.automatic).catch(() => undefined)}
      >
        <span>Look for updates daily</span>
        {state.automatic ? <Check size={14} aria-hidden="true" /> : null}
      </button>
      <button
        type="button"
        role="menuitem"
        className="settings-menu-item"
        disabled={busy}
        onClick={() => void updates.check().catch(() => undefined)}
      >
        <span>Check for updates</span>
        <span className="settings-menu-note" role="status">
          {result}
        </span>
      </button>
      <div className="settings-menu-divider" />
    </div>
  );
}

/** One place for what is set once and rarely touched: theme, keys, shortcuts, sign-out. */
export function SettingsMenu({ actions, expanded }: SettingsMenuProps) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return undefined;
    const onDown = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [open]);

  // The registry disables the theme in use, so that is the selected one.
  const themes = [...actions.values()].filter((action) => action.id.startsWith("theme."));

  const moveFocus = (step: number): void => {
    const items = Array.from(
      rootRef.current?.querySelectorAll<HTMLElement>('[role^="menuitem"]:not(:disabled)') ?? [],
    );
    if (items.length === 0) return;
    const at = items.indexOf(document.activeElement as HTMLElement);
    items[(at + step + items.length) % items.length].focus();
  };

  return (
    <div
      className="settings-menu-anchor"
      ref={rootRef}
      onKeyDown={(event) => {
        if (!open) return;
        if (event.key === "Escape") {
          event.stopPropagation();
          setOpen(false);
          triggerRef.current?.focus();
        } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          moveFocus(event.key === "ArrowDown" ? 1 : -1);
        }
      }}
    >
      <button
        type="button"
        ref={triggerRef}
        className={`activity-btn${open ? " is-open" : ""}`}
        aria-label="Settings"
        aria-haspopup="menu"
        aria-expanded={open}
        title="Theme, API keys, shortcuts"
        onClick={() => setOpen((was) => !was)}
      >
        <Settings size={20} strokeWidth={1.75} aria-hidden="true" />
        {expanded ? <span className="activity-label">Settings</span> : null}
      </button>
      {open ? (
        <div className="settings-menu" role="menu" aria-label="Settings">
          {themes.length > 0 ? (
            <div role="group" aria-label="Theme">
              <div className="settings-menu-title">Theme</div>
              {themes.map((theme) => (
                <button
                  key={theme.id}
                  type="button"
                  role="menuitemradio"
                  aria-checked={!theme.enabled}
                  className="settings-menu-item"
                  onClick={() => {
                    if (theme.enabled) theme.run();
                  }}
                >
                  <span>{theme.title}</span>
                  {theme.enabled ? null : <Check size={14} aria-hidden="true" />}
                </button>
              ))}
              <div className="settings-menu-divider" />
            </div>
          ) : null}
          <UpdateItems />
          {ITEMS.map(({ id, label, danger }) => {
            const action = actions.get(id);
            if (!action) return null;
            return (
              <button
                key={id}
                type="button"
                role="menuitem"
                className={`settings-menu-item${danger ? " is-danger" : ""}`}
                disabled={!action.enabled}
                onClick={() => {
                  setOpen(false);
                  action.run();
                }}
              >
                <span>{label || action.title}</span>
                {action.keys ? <kbd>{formatChord(action.keys)}</kbd> : null}
              </button>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}
