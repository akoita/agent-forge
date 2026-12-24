import { useEffect, useRef } from "react";
import type { WorkspaceTransport } from "../types/workspace";
import { BRIDGE_RESTARTED_NOTE } from "../utils/settleTurn";
import type { useConnection } from "./connection";
import type { Notices } from "./notices";

interface SignInDeps {
  client: WorkspaceTransport;
  conn: ReturnType<typeof useConnection>;
  notices: Notices;
  /** Reconnect the chats that gave up while signed out. */
  resumeChats: () => void;
}

/**
 * Follow the sign-in every project of this tab shares.
 *
 * When the bridge refuses to renew it, the tab says so and its polling stops.
 * It comes back by itself after a sign-in here, or in another tab of this
 * browser: returning to the window tries once more.
 */
export function useSignInState(deps: SignInDeps): void {
  const latest = useRef(deps);
  useEffect(() => {
    latest.current = deps;
  });
  const { client } = deps;
  useEffect(() => {
    if (!client.onSignInChange) return undefined;
    let signedOut = false;
    const unsubscribe = client.onSignInChange((signedIn) => {
      const { conn, notices, resumeChats } = latest.current;
      if (!signedIn) {
        if (!conn.connected) return;
        signedOut = true;
        conn.setConnected(false);
        notices.setStatus("Disconnected: signed out");
        notices.setError(BRIDGE_RESTARTED_NOTE);
        return;
      }
      if (!signedOut) return;
      signedOut = false;
      notices.clearError();
      // The project the user signed in from connects through its own form.
      if (conn.connecting) return;
      conn.setConnected(true);
      notices.setStatus("Connected");
      resumeChats();
    });
    const onFocus = () => {
      if (signedOut) void client.reauthenticate?.();
    };
    window.addEventListener("focus", onFocus);
    return () => {
      unsubscribe();
      window.removeEventListener("focus", onFocus);
    };
  }, [client]);
}
