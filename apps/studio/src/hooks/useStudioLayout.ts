import { useCallback, useEffect, useRef, useState } from "react";
import { DEFAULT_LAYOUT, type StudioLayout, type WorkspaceTransport } from "../types/workspace";

const SAVE_DELAY_MS = 400;

/**
 * The pane layout for the open folder. It loads from the bridge when a folder
 * opens and saves back a moment after each change, since Studio keeps nothing
 * in browser storage.
 */
export function useStudioLayout(
  client: Pick<WorkspaceTransport, "getLayout" | "saveLayout">,
  workspaceRoot: string,
  connected: boolean,
  /** Load only while this project is on screen; reloads when it comes back. */
  active = true,
): [StudioLayout, (change: Partial<StudioLayout>) => void] {
  const [layout, setLayout] = useState<StudioLayout>(DEFAULT_LAYOUT);
  const dirty = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    dirty.current = false;
    if (!connected || !active || !workspaceRoot || !client.getLayout) {
      return;
    }
    let stale = false;
    client
      .getLayout()
      .then((saved) => {
        if (!stale && !dirty.current) setLayout({ ...DEFAULT_LAYOUT, ...(saved ?? {}) });
      })
      .catch(() => {
        // An older bridge without the route: keep the defaults.
      });
    return () => {
      stale = true;
    };
  }, [active, client, workspaceRoot, connected]);

  useEffect(() => {
    if (!dirty.current || !client.saveLayout || !workspaceRoot) {
      return;
    }
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      void client.saveLayout?.(layout).catch(() => {});
    }, SAVE_DELAY_MS);
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, [client, layout, workspaceRoot]);

  const update = useCallback((change: Partial<StudioLayout>) => {
    dirty.current = true;
    setLayout((prev) => ({ ...prev, ...change }));
  }, []);

  return [layout, update];
}
