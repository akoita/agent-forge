import { useEffect, useRef, useState } from "react";

interface CopyButtonProps {
  /** The text to copy, or a function that builds it on click. */
  text: string | (() => string);
  /** Accessible name, for example "Copy message". */
  label: string;
  /** Visible text; by default only an icon shows. */
  children?: string;
  className?: string;
}

/** Copies text to the clipboard and says "Copied" for a moment. */
export function CopyButton({ text, label, children, className }: CopyButtonProps) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);

  const copy = async (): Promise<void> => {
    const value = typeof text === "function" ? text() : text;
    try {
      await navigator.clipboard.writeText(value);
      setState("copied");
    } catch {
      setState("failed");
    }
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setState("idle"), 1500);
  };

  const shown = state === "copied" ? "Copied" : state === "failed" ? "Copy failed" : children;
  return (
    <button
      type="button"
      className={className ? `copy-button ${className}` : "copy-button"}
      aria-label={state === "idle" ? label : shown}
      title={label}
      onClick={(ev) => {
        // Inside a <summary>, a click would also open or close the details.
        ev.preventDefault();
        ev.stopPropagation();
        void copy();
      }}
    >
      {shown ?? (
        <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true">
          <rect x="5" y="5" width="8.5" height="8.5" rx="1.5" fill="none" stroke="currentColor" strokeWidth="1.3" />
          <path d="M3.5 10.5h-.5A1.5 1.5 0 0 1 1.5 9V3A1.5 1.5 0 0 1 3 1.5h6A1.5 1.5 0 0 1 10.5 3v.5" fill="none" stroke="currentColor" strokeWidth="1.3" />
        </svg>
      )}
    </button>
  );
}
