import { useEffect, useMemo, useRef, useState } from "react";
import type { WorkspaceTransport } from "../types/workspace";

/** Read `#token=...` from the address bar once and remove it so it is never kept. */
export function takeFragmentToken(): string {
  return takeFragment("token");
}

/** Read `#invite=...`, the single-use token of an invite link, and remove it. */
export function takeFragmentInvite(): string {
  return takeFragment("invite");
}

function takeFragment(key: string): string {
  if (typeof window === "undefined") {
    return "";
  }
  const params = new URLSearchParams(window.location.hash.replace(/^#/, ""));
  const token = params.get(key)?.trim() ?? "";
  if (token) {
    params.delete(key);
    const rest = params.toString();
    window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${rest ? `#${rest}` : ""}`);
  }
  return token;
}

/** Bridge connection flags and the open folder. */
export function useConnection(client: WorkspaceTransport) {
  const [connected, setConnected] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [workspaceRoot, setWorkspaceRoot] = useState("");
  const [openingWorkspace, setOpeningWorkspace] = useState(false);
  const [applyingDiff, setApplyingDiff] = useState(false);
  return useMemo(
    () => ({
      connected,
      connecting,
      workspaceRoot,
      openingWorkspace,
      applyingDiff,
      canOpenFolder: Boolean(client.openWorkspace),
      setConnected,
      setConnecting,
      setWorkspaceRoot,
      setOpeningWorkspace,
      setApplyingDiff,
    }),
    [applyingDiff, client, connected, connecting, openingWorkspace, workspaceRoot],
  );
}

/**
 * Connect on load without typing the token: `agent-forge studio` opens a link
 * whose fragment carries it (never sent to a server), and a reload reuses the
 * session cookie.
 */
export function useAutoConnect(
  client: WorkspaceTransport,
  connectWithToken: (token: string) => Promise<void>,
  finishConnect: (authenticate: () => Promise<boolean>) => Promise<void>,
): void {
  const tried = useRef(false);
  useEffect(() => {
    if (tried.current) return;
    tried.current = true;
    const token = takeFragmentToken();
    if (token) {
      void connectWithToken(token);
      return;
    }
    const invite = takeFragmentInvite();
    if (invite && client.redeemInvite) {
      const redeem = client.redeemInvite.bind(client);
      void finishConnect(async () => {
        await redeem(invite);
        return true;
      });
      return;
    }
    if (client.resumeSession) {
      const resume = client.resumeSession.bind(client);
      void finishConnect(() => resume().catch(() => false));
    }
  }, [client, connectWithToken, finishConnect]);
}
