import {
  Blocks,
  BookMarked,
  ChevronsLeft,
  ChevronsRight,
  Columns2,
  Files,
  GitCompare,
  History,
  Keyboard,
  KeyRound,
  MessageSquare,
  Network,
  SquareTerminal,
  SunMoon,
  type LucideIcon,
} from "lucide-react";
import { formatChord, type StudioAction } from "../utils/actions";

/**
 * Activity bar slots, top group then bottom group, each naming a registry action.
 * A view that already has a control on screen (the action palette shortcut in the
 * header, the Verify pill and Processes in the status bar) gets no slot here.
 */
const TOP: { id: string; icon: LucideIcon; label: string }[] = [
  { id: "view.explorer", icon: Files, label: "Files" },
  { id: "agent.reviewDiffs", icon: GitCompare, label: "Changes" },
  { id: "view.agent", icon: MessageSquare, label: "Agent" },
  { id: "view.sessions", icon: History, label: "Sessions" },
  { id: "view.terminal", icon: SquareTerminal, label: "Terminal" },
  { id: "view.memory", icon: BookMarked, label: "Memory" },
  { id: "view.extensions", icon: Blocks, label: "Extensions" },
  { id: "view.superAgent", icon: Network, label: "Super-Agent" },
];
const BOTTOM: { id: string; icon: LucideIcon; label: string }[] = [
  { id: "view.focus", icon: Columns2, label: "Focus" },
  { id: "view.theme", icon: SunMoon, label: "Theme" },
  { id: "settings.apiKeys", icon: KeyRound, label: "API Keys" },
  { id: "help.shortcuts", icon: Keyboard, label: "Shortcuts" },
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
 * The vertical bar of views on the left. Every slot is a registry action, so
 * its title, shortcut and enabled state match the command palette.
 */
export function ActivityBar({ actions, pressed, badges = {}, live = {}, expanded = false }: ActivityBarProps) {
  const byId = new Map(actions.map((a) => [a.id, a]));
  const slot = ({ id, icon: Icon, label }: (typeof TOP)[number]) => {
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
        className={`activity-btn${pressed[id] ? " is-active" : ""}`}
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
  const labels = byId.get("view.activityLabels");
  const Chevrons = expanded ? ChevronsLeft : ChevronsRight;
  return (
    <nav className={`activity-bar${expanded ? " is-expanded" : ""}`} aria-label="Views">
      <div className="activity-bar-group">{TOP.map(slot)}</div>
      <div className="activity-bar-group">
        {BOTTOM.map(slot)}
        {labels ? (
          <button
            type="button"
            className="activity-btn"
            aria-label={expanded ? "Hide labels" : "Show labels"}
            aria-expanded={expanded}
            title={labels.title}
            onClick={labels.run}
          >
            <Chevrons size={20} strokeWidth={1.75} aria-hidden="true" />
            {expanded ? <span className="activity-label">Hide labels</span> : null}
          </button>
        ) : null}
      </div>
    </nav>
  );
}
