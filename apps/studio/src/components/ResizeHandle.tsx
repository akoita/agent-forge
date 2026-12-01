import { useRef, type KeyboardEvent, type PointerEvent, type RefObject } from "react";

interface ResizeHandleProps {
  /** Width of the pane after the handle, in percent of the container. */
  value: number;
  min: number;
  max: number;
  /** Width restored by a double click or the Home key. */
  defaultValue: number;
  /** The flex row both panes live in; widths are measured against it. */
  containerRef: RefObject<HTMLElement | null>;
  onChange: (value: number) => void;
  label: string;
  /** Which pane the handle sizes: the one after it (default) or the one before it. */
  pane?: "after" | "before";
  /** `percent` of the container (default) or CSS `px`. */
  unit?: "percent" | "px";
}

const KEY_STEP = { percent: 2, px: 16 };

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

/**
 * A vertical splitter that resizes the pane to its right. Drag it, use the
 * arrow keys when it has focus, or double-click to restore the default width.
 */
export function ResizeHandle({
  value,
  min,
  max,
  defaultValue,
  containerRef,
  onChange,
  label,
  pane = "after",
  unit = "percent",
}: ResizeHandleProps) {
  const dragging = useRef(false);

  const widthAt = (clientX: number): number | null => {
    const rect = containerRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0) {
      return null;
    }
    const span = pane === "after" ? rect.right - clientX : clientX - rect.left;
    return clamp(unit === "px" ? span : (span / rect.width) * 100, min, max);
  };

  const onPointerDown = (event: PointerEvent<HTMLDivElement>): void => {
    if (event.button !== 0) {
      return;
    }
    event.preventDefault();
    dragging.current = true;
    event.currentTarget.setPointerCapture?.(event.pointerId);
    document.body.classList.add("is-resizing");
  };

  const onPointerMove = (event: PointerEvent<HTMLDivElement>): void => {
    if (!dragging.current) {
      return;
    }
    const next = widthAt(event.clientX);
    if (next !== null) {
      onChange(next);
    }
  };

  const stop = (event: PointerEvent<HTMLDivElement>): void => {
    if (!dragging.current) {
      return;
    }
    dragging.current = false;
    event.currentTarget.releasePointerCapture?.(event.pointerId);
    document.body.classList.remove("is-resizing");
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>): void => {
    let next: number | null = null;
    // Arrows move the handle; the sized pane grows or shrinks to match.
    const step = KEY_STEP[unit] * (pane === "after" ? 1 : -1);
    if (event.key === "ArrowLeft") {
      next = value + step;
    } else if (event.key === "ArrowRight") {
      next = value - step;
    } else if (event.key === "Home") {
      next = defaultValue;
    }
    if (next !== null) {
      event.preventDefault();
      onChange(clamp(next, min, max));
    }
  };

  return (
    <div
      className="resize-handle"
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuenow={Math.round(value)}
      aria-valuemin={min}
      aria-valuemax={max}
      tabIndex={0}
      title="Drag to resize. Double-click to reset."
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={stop}
      onPointerCancel={stop}
      onDoubleClick={() => onChange(defaultValue)}
      onKeyDown={onKeyDown}
    />
  );
}
