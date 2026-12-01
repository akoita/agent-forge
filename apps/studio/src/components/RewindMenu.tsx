import { History } from "lucide-react";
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

interface RewindMenuProps {
  /** 1-based turn this menu rewinds to before. */
  turn: number;
  disabled?: boolean;
  onRewind: (turn: number, scope: RewindScope) => void;
}

/**
 * "Rewind" on a turn: undo its file changes, its messages, or both. Every
 * rewind is saved first, so it can itself be undone.
 */
export function RewindMenu({ turn, disabled = false, onRewind }: RewindMenuProps) {
  // Where the open menu sits. Timeline items contain their paint, so the menu
  // is portalled to <body> and fixed to the window; it opens upwards when
  // there is no room below.
  const [position, setPosition] = useState<CSSProperties | null>(null);
  const open = position !== null;
  const rootRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  const toggle = () => {
    const rect = triggerRef.current?.getBoundingClientRect();
    if (open || !rect) {
      setPosition(null);
      return;
    }
    const right = Math.max(window.innerWidth - rect.right, 8);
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
        className="rewind-trigger"
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={disabled}
        title={disabled ? "Wait for the turn to finish" : "Rewind to before this turn"}
        onClick={toggle}
      >
        <History size={14} aria-hidden="true" />
        <span>Rewind</span>
      </button>
      {position
        ? createPortal(
            <div
              ref={menuRef}
              className="rewind-menu"
              style={position}
              role="menu"
              aria-label={`Rewind turn ${turn}`}
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  setPosition(null);
                  triggerRef.current?.focus();
                }
              }}
            >
              {CHOICES.map((choice, idx) => (
                <button
                  key={choice.scope}
                  type="button"
                  role="menuitem"
                  className="rewind-item"
                  autoFocus={idx === 0}
                  onClick={() => {
                    setPosition(null);
                    onRewind(turn, choice.scope);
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
