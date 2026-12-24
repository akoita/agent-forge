import type { LucideIcon } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { formatChord, type StudioAction } from "../utils/actions";

interface RailMenuProps {
  label: string;
  icon: LucideIcon;
  /** Tooltip of the button: what the menu holds. */
  title: string;
  /** The rail shows labels beside its icons. */
  expanded: boolean;
  /** The menu's items; `close` closes the menu. */
  children: (close: () => void) => ReactNode;
}

/** A button at the foot of the activity bar and the menu it opens. */
export function RailMenu({ label, icon: Icon, title, expanded, children }: RailMenuProps) {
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
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        title={title}
        onClick={() => setOpen((was) => !was)}
      >
        <Icon size={20} strokeWidth={1.75} aria-hidden="true" />
        {expanded ? <span className="activity-label">{label}</span> : null}
      </button>
      {open ? (
        <div className="settings-menu" role="menu" aria-label={label}>
          {children(() => setOpen(false))}
        </div>
      ) : null}
    </div>
  );
}

interface MenuActionsProps {
  items: { id: string; label: string; danger?: boolean }[];
  /** Registry actions by id; items without one are left out. */
  actions: Map<string, StudioAction>;
  onPick: () => void;
}

/** Menu items that run a registry action. */
export function MenuActions({ items, actions, onPick }: MenuActionsProps) {
  return items.map(({ id, label, danger }) => {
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
          onPick();
          action.run();
        }}
      >
        <span>{label}</span>
        {action.keys ? <kbd>{formatChord(action.keys)}</kbd> : null}
      </button>
    );
  });
}
