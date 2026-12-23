import { Blocks, BookMarked, ChevronsLeft, ChevronsRight, Files, History, MessageSquare, type LucideIcon } from "lucide-react";
import { formatChord, type StudioAction } from "../utils/actions";
import { HelpMenu } from "./HelpMenu";
import { SettingsMenu } from "./SettingsMenu";

interface Slot {
  id: string;
  icon: LucideIcon;
  label: string;
}

/** The one chat, where both agents answer. */
const CHAT: Slot = { id: "view.agent", icon: MessageSquare, label: "Chat" };
/** The side panels, which share the one slot beside the chat. */
const PANELS: Slot[] = [
  { id: "view.sessions", icon: History, label: "Sessions" },
  { id: "view.explorer", icon: Files, label: "Files" },
  { id: "view.memory", icon: BookMarked, label: "Memory" },
  { id: "view.extensions", icon: Blocks, label: "Extensions" },
];

interface ActivityBarProps {
  actions: StudioAction[];
  /** Views that are open, by action id; shown as pressed. */
  pressed: Record<string, boolean>;
  /** Counts shown on a slot, by action id. */
  badges?: Record<string, number>;
  /** Work running behind a slot, by action id; shown as a live dot with its count in the tooltip. */
  live?: Record<string, number>;
  /** Labels beside the icons. */
  expanded?: boolean;
}

/**
 * The rail on the left picks what the left of the window shows: the chat, then
 * the one panel beside it. What opens on the right (Changes, Terminal) is
 * toggled in the top bar, whose first button hides this rail, and help and preferences sit in the two menus at its foot. Every slot
 * is a registry action, so its title, shortcut and enabled state match the
 * command palette.
 */
export function ActivityBar({ actions, pressed, badges = {}, live = {}, expanded = false }: ActivityBarProps) {
  const byId = new Map(actions.map((a) => [a.id, a]));
  const resize = byId.get("view.activityLabels");
  const ResizeIcon = expanded ? ChevronsLeft : ChevronsRight;
  const slot = ({ id, icon: Icon, label }: Slot) => {
    const action = byId.get(id);
    if (!action) return null;
    const keys = action.keys ? ` (${formatChord(action.keys)})` : "";
    const badge = badges[id] ?? 0;
    const isToggle = id in pressed;
    const working = live[id] ?? 0;
    const liveText = working > 0 ? ` · ${working} working` : "";
    const waitingText = badge > 0 ? ` · ${badge} need you` : "";
    return (
      <button
        key={id}
        type="button"
        className={`activity-btn${pressed[id] ? " is-active" : ""}${id === CHAT.id ? " is-place" : ""}`}
        aria-label={label}
        aria-pressed={isToggle ? Boolean(pressed[id]) : undefined}
        title={`${action.title}${keys}${liveText}${waitingText}`}
        disabled={!action.enabled}
        onClick={action.run}
      >
        <Icon size={20} strokeWidth={1.75} aria-hidden="true" />
        {expanded ? <span className="activity-label">{label}</span> : null}
        {working > 0 ? <span className="activity-live" data-testid={`live-${id}`} aria-hidden="true" /> : null}
        {badge > 0 ? <span className="activity-badge">{badge > 99 ? "99+" : badge}</span> : null}
      </button>
    );
  };
  return (
    <nav className={`activity-bar${expanded ? " is-expanded" : ""}`} aria-label="Views">
      <div className="activity-bar-group">
        {slot(CHAT)}
        <div className="activity-bar-divider" aria-hidden="true" />
        {PANELS.map(slot)}
      </div>
      <div className="activity-bar-group">
        {resize ? (
          <button
            type="button"
            className="activity-btn"
            aria-label={expanded ? "Collapse" : "Expand"}
            title={resize.title}
            onClick={resize.run}
          >
            <ResizeIcon size={20} strokeWidth={1.75} aria-hidden="true" />
            {expanded ? <span className="activity-label">Collapse</span> : null}
          </button>
        ) : null}
        <HelpMenu actions={byId} expanded={expanded} />
        <SettingsMenu actions={byId} expanded={expanded} />
      </div>
    </nav>
  );
}
