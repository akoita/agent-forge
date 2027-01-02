import { useCallback, useEffect, useLayoutEffect, useRef, type RefObject } from "react";

/** How close to the bottom, in pixels, still counts as "reading the newest output". */
const NEAR_BOTTOM_PX = 80;

/**
 * Keep a scroll box at its newest content while the reader is at the bottom (#454).
 *
 * New content scrolls into view only when the reader was already near the
 * bottom, so scrolling up to read earlier output is never interrupted.
 * `jumpKey` changes (a new session, a prompt just sent) always jump to the end.
 *
 * Returns an `onScroll` handler for the box.
 */
export function useFollowBottom(
  ref: RefObject<HTMLElement | null>,
  content: unknown,
  jumpKey: unknown,
): () => void {
  const following = useRef(true);
  const lastJumpKey = useRef(jumpKey);
  const lastWidth = useRef(0);

  const onScroll = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    // A panel opening beside the box rewraps its text, and the browser scrolls
    // to compensate: that is not the reader leaving the bottom.
    if (following.current && el.clientWidth !== lastWidth.current) {
      lastWidth.current = el.clientWidth;
      el.scrollTop = el.scrollHeight;
      return;
    }
    following.current = el.scrollHeight - el.scrollTop - el.clientHeight <= NEAR_BOTTOM_PX;
  }, [ref]);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (lastJumpKey.current !== jumpKey) {
      lastJumpKey.current = jumpKey;
      following.current = true;
    }
    if (following.current) el.scrollTop = el.scrollHeight;
  }, [ref, content, jumpKey]);

  // Cards that grow after they render (a receipt, streamed output, a markdown
  // block) change the height without a new timeline entry: follow those too.
  const observer = useRef<ResizeObserver | null>(null);
  useEffect(() => {
    if (typeof ResizeObserver === "undefined") return;
    observer.current = new ResizeObserver(() => {
      const el = ref.current;
      if (el && following.current) el.scrollTop = el.scrollHeight;
    });
    // A card that appears without a timeline entry, such as the threads' live
    // line, is new to the observer: watch it from its first render.
    const el = ref.current;
    const added = new MutationObserver(() => {
      if (!el) return;
      for (const child of Array.from(el.children)) observer.current?.observe(child);
      if (following.current) el.scrollTop = el.scrollHeight;
    });
    if (el) added.observe(el, { childList: true });
    return () => {
      added.disconnect();
      observer.current?.disconnect();
    };
  }, [ref]);
  useEffect(() => {
    const el = ref.current;
    if (!el || !observer.current) return;
    lastWidth.current = el.clientWidth;
    observer.current.observe(el);
    for (const child of Array.from(el.children)) observer.current.observe(child);
  }, [ref, content]);

  return onScroll;
}
