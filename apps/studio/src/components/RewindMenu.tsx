import { GitFork, History, type LucideIcon } from "lucide-react";
import { type CSSProperties, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { RewindScope } from "../types/acp";

const CHOICES: { scope: RewindScope; title: string; detail: string }[] = [
  {
    scope: "both",
    title: "Rewind files and conversation",
    detail: "Back to before this turn; the prompt returns to the box.",
  },
  {
    scope: "code",
    title: "Rewind files only",
    detail: "Undo this turn's file changes and keep the messages.",
  },
  {
    scope: "conversation",
    title: "Rewind conversation only",
    detail: "Drop this turn and later ones; files stay as they are.",
  },
];

/** Roughly the open menu's height, to choose whether it opens up or down. */
const MENU_HEIGHT = 200;

/** The open menu's width, as in the stylesheet. */
const MENU_WIDTH = 300;

const FORK_CHOICES: { code: boolean; title: string; detail: string }[] = [
  {
    code: true,
    title: "Fork with files",
    detail: "New session with the messages up to here; files go back to the end of this turn.",
  },
  {
    code: false,
    title: "Fork conversation only",
    detail: "New session with the messages up to here; files stay as they are.",
  },
];

interface RewindMenuProps {
  /** 1-based turn this menu rewinds to before. */
  turn: number;
  disabled?: boolean;
  /** The Super-Agent took this turn or a later one: say that its threads are not rewound. */
  keepsThreads?: boolean;
  onRewind: (turn: number, scope: RewindScope) => void;
}

/**
 * "Rewind" on a turn: undo its file changes, its messages, or both. Every
 * rewind is saved first, so it can itself be undone.
 */
export function RewindMenu({ turn, disabled = false, keepsThreads = false, onRewind }: RewindMenuProps) {
  return (
    <TurnMenu
      label="Rewind"
      icon={History}
      menuLabel={`Rewind turn ${turn}`}
      title={disabled ? "Wait for the turn to finish" : "Rewind to before this turn"}
      disabled={disabled}
      choices={CHOICES.map((choice) => ({
        ...choice,
        detail: keepsThreads && choice.scope !== "code" ? `${choice.detail} Threads keep running.` : choice.detail,
        key: choice.scope, run: () => onRewind(turn, choice.scope),
      }))}
    />
  );
}

interface ForkMenuProps {
  /** 1-based turn the fork keeps up to. */
  turn: number;
  disabled?: boolean;
  onFork: (turn: number, code: boolean) => void;
}

/** "Fork" on a turn: a new session that keeps this turn and the ones before it. */
export function ForkMenu({ turn, disabled = false, onFork }: ForkMenuProps) {
  return (
    <TurnMenu
      label="Fork"
      icon={GitFork}
      menuLabel={`Fork from turn ${turn}`}
      title={disabled ? "Wait for the turn to finish" : "Start a new session from this turn"}
      disabled={disabled}
      choices={FORK_CHOICES.map((choice) => ({
        ...choice,
        key: choice.code ? "code" : "talk",
        run: () => onFork(turn, choice.code),
      }))}
    />
  );
}

export interface TurnMenuProps {
  label: string;
  icon: LucideIcon;
  menuLabel: string;
  title: string;
  disabled: boolean;
  choices: { key: string; title: string; detail: string; disabled?: boolean; run: () => void }[];
  /** Class of the button that opens the menu. */
  triggerClass?: string;
  /** Show only the icon; the menu's name labels the button. */
  iconOnly?: boolean;
}

/** A small button on a turn or a card that opens a menu of choices, portalled to <body>. */
export function TurnMenu({
  label,
  icon: Icon,
  menuLabel,
  title,
  disabled,
  choices,
  triggerClass = "rewind-trigger",
  iconOnly = false,
}: TurnMenuProps) {
  // Where the open menu sits. Timeline items contain their paint, so the menu
  // is portalled to <body> and fixed to the window; it opens upwards when
  // there is no room below.
  const [position, setPosition] = useState<CSSProperties | null>(null);
  const open = position !== null;
  const firstEnabled = choices.findIndex((choice) => !choice.disabled);
  const rootRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  const toggle = () => {
    const rect = triggerRef.current?.getBoundingClientRect();
    if (open || !rect) {
      setPosition(null);
      return;
    }
    // Under the button's right edge, but never past either side of the window.
    const right = Math.max(Math.min(window.innerWidth - rect.right, window.innerWidth - MENU_WIDTH - 8), 8);
    const below = window.innerHeight - rect.bottom;
    setPosition(
      below >= MENU_HEIGHT || below >= rect.top
        ? { top: rect.bottom + 4, right }
        : { bottom: window.innerHeight - rect.top + 4, right },
    );
  };

  useEffect(() => {
    if (!open) return;
    const close = () => setPosition(null);
    const inside = (event: Event) =>
      Boolean(rootRef.current?.contains(event.target as Node) || menuRef.current?.contains(event.target as Node));
    const onDown = (event: MouseEvent) => {
      if (!inside(event)) close();
    };
    const onScroll = (event: Event) => {
      if (!inside(event)) close();
    };
    window.addEventListener("mousedown", onDown);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("mousedown", onDown);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", close);
    };
  }, [open]);

  return (
    <div className="rewind" ref={rootRef}>
      <button
        type="button"
        ref={triggerRef}
        className={triggerClass}
        aria-label={iconOnly ? menuLabel : undefined}
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={disabled}
        title={title}
        onClick={toggle}
      >
        <Icon size={14} aria-hidden="true" />
        {iconOnly ? null : <span>{label}</span>}
      </button>
      {position
        ? createPortal(
            <div
              ref={menuRef}
              className="rewind-menu"
              style={position}
              role="menu"
              aria-label={menuLabel}
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  setPosition(null);
                  triggerRef.current?.focus();
                }
              }}
            >
              {choices.map((choice, idx) => (
                <button
                  key={choice.key}
                  type="button"
                  role="menuitem"
                  className="rewind-item"
                  autoFocus={idx === firstEnabled}
                  disabled={choice.disabled}
                  onClick={() => {
                    setPosition(null);
                    choice.run();
                  }}
                >
                  <strong>{choice.title}</strong>
                  <span>{choice.detail}</span>
                </button>
              ))}
            </div>,
            document.body,
          )
        : null}
    </div>
  );
}
