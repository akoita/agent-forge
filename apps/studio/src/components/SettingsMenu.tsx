import { Check, Settings } from "lucide-react";
import { useDesktopUpdate } from "../state/desktopUpdates";
import type { StudioAction } from "../utils/actions";
import { MenuActions, RailMenu } from "./RailMenu";

interface SettingsMenuProps {
  /** Registry actions by id; the menu shows the ones it knows and that exist. */
  actions: Map<string, StudioAction>;
  /** The rail shows labels beside its icons. */
  expanded: boolean;
}

/** Preferences and account actions, in the order the menu shows them. */
const ITEMS = [
  { id: "settings.apiKeys", label: "API keys…" },
  { id: "session.disconnect", label: "Disconnect", danger: true },
  { id: "app.quit", label: "Quit" },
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

/** One place for what is set once and rarely touched: theme, keys, updates, sign-out and quit. */
export function SettingsMenu({ actions, expanded }: SettingsMenuProps) {
  // The registry disables the theme in use, so that is the selected one.
  const themes = [...actions.values()].filter((action) => action.id.startsWith("theme."));
  return (
    <RailMenu label="Settings" icon={Settings} title="Theme, API keys, updates" expanded={expanded}>
      {(close) => (
        <>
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
          <MenuActions items={ITEMS} actions={actions} onPick={close} />
        </>
      )}
    </RailMenu>
  );
}
