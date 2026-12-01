import { useCallback, useEffect, useState } from "react";
import type {
  PendingDiffItem,
  SuperAdmissionMode,
  SuperStateResponse,
  SuperTicket,
  WorkspaceTransport,
} from "../types/workspace";
import type { Notices } from "./notices";

const SUPER_POLL_INTERVAL_MS = 3000;

interface SuperAgentDeps {
  client: WorkspaceTransport;
  notices: Notices;
  reloadWorkspace: () => Promise<void>;
  /** Provider and model the workers use, from the agent session. */
  workerProvider: string;
  workerModel: string;
  /** Show a ticket's branch diff in the review pane. */
  reviewDiff: (firstId: string) => void;
}

/** Super-Agent board state, ticket diffs and the calls that move tickets. */
export function useSuperAgent({ client, notices, reloadWorkspace, workerProvider, workerModel, reviewDiff }: SuperAgentDeps) {
  const [state, setState] = useState<SuperStateResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [diffs, setDiffs] = useState<PendingDiffItem[]>([]);
  const { setStatus, setError, reportError } = notices;

  /** Run one board call with the shared loading flag and error reporting. */
  const call = useCallback(
    async <T,>(fn: () => Promise<T>, fallback: string): Promise<T | null> => {
      setLoading(true);
      setError("");
      try {
        return await fn();
      } catch (err) {
        reportError(err, fallback);
        return null;
      } finally {
        setLoading(false);
      }
    },
    [reportError, setError],
  );

  const load = useCallback(async () => {
    if (!client.getSuperState) return;
    setLoading(true);
    try {
      setState(await client.getSuperState());
    } catch (err) {
      reportError(err, "Failed to load Super-Agent state.");
    } finally {
      setLoading(false);
    }
  }, [client, reportError]);

  const routeInput = useCallback(
    async (rawText: string, mode: SuperAdmissionMode, allowQuestion = false): Promise<SuperStateResponse | null> => {
      if (!client.routeSuperInput) return null;
      const next = await call(() => client.routeSuperInput!(rawText, mode, allowQuestion), "Failed to route Super-Agent input.");
      if (next) {
        setState(next);
        if (next.routed !== false) {
          const admitted = next.admitted_ids?.length ?? 0;
          setStatus(
            admitted > 0 ? `Planned ${admitted} ticket(s). Choose Run tickets to start workers.` : "Planned Super-Agent input",
          );
        }
      }
      return next;
    },
    [call, client, setStatus],
  );

  const dispatch = useCallback(
    async (verifyCommand: string) => {
      if (!client.dispatchSuperTickets) return;
      const next = await call(
        () =>
          client.dispatchSuperTickets!({
            provider: workerProvider || undefined,
            model: workerModel || undefined,
            verifyCommand,
          }),
        "Failed to start Super-Agent workers.",
      );
      if (next) {
        setState(next);
        setStatus("Super-Agent workers started");
      }
    },
    [call, client, setStatus, workerModel, workerProvider],
  );

  const cancelTicket = useCallback(
    async (ticket: SuperTicket) => {
      if (!client.cancelSuperTicket) return;
      const next = await call(() => client.cancelSuperTicket!(ticket.ticket_id), "Failed to cancel ticket.");
      if (next) {
        setState(next);
        setStatus(`Cancelled ${ticket.ticket_id}`);
      }
    },
    [call, client, setStatus],
  );

  const resolveInbox = useCallback(
    async (itemId: string, decision: "approve" | "reject") => {
      if (!client.resolveSuperInbox) return;
      const next = await call(() => client.resolveSuperInbox!(itemId, decision), "Failed to resolve Inbox item.");
      if (next) {
        setState(next);
        setStatus(`Inbox item ${itemId}: ${decision}`);
      }
    },
    [call, client, setStatus],
  );

  const integrateReady = useCallback(
    async (ticketIds?: string[]) => {
      if (!client.integrateSuperReady) return;
      await call(async () => {
        setState(await client.integrateSuperReady!("merge", ticketIds));
        await reloadWorkspace();
        setStatus(ticketIds ? "Integrated the reviewed Super-Agent ticket" : "Integrated checked Super-Agent tickets");
      }, "Failed to integrate verified tickets.");
    },
    [call, client, reloadWorkspace, setStatus],
  );

  const reviewTicketDiff = useCallback(
    async (ticket: SuperTicket) => {
      if (!client.getSuperTicketDiff) return;
      const resp = await call(() => client.getSuperTicketDiff!(ticket.ticket_id), `Failed to load diff for ${ticket.ticket_id}`);
      if (!resp) return;
      const mapped: PendingDiffItem[] = resp.files.map((file) => ({
        id: `super:${ticket.ticket_id}:${file.path}`,
        toolCallId: ticket.ticket_id,
        title: ticket.title,
        path: file.path,
        oldText: file.oldText,
        newText: file.newText,
        applied: false,
      }));
      if (mapped.length === 0) {
        setStatus(`No branch diff files found for ${ticket.ticket_id}`);
        return;
      }
      const ids = new Set(mapped.map((m) => m.id));
      setDiffs((prev) => [...prev.filter((item) => !ids.has(item.id)), ...mapped]);
      reviewDiff(mapped[0].id);
    },
    [call, client, reviewDiff, setStatus],
  );

  // Poll while workers run; reload files once they stop.
  const running = Boolean(state?.dispatch?.running);
  useEffect(() => {
    if (!running || !client.getSuperState) return undefined;
    const getState = client.getSuperState.bind(client);
    const timer = window.setInterval(() => {
      getState()
        .then((next) => {
          setState(next);
          if (!next.dispatch?.running) void reloadWorkspace();
        })
        .catch(() => undefined);
    }, SUPER_POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [client, running, reloadWorkspace]);

  const reset = useCallback(() => {
    setState(null);
    setDiffs([]);
  }, []);

  return { state, loading, diffs, load, routeInput, dispatch, cancelTicket, resolveInbox, integrateReady, reviewTicketDiff, reset };
}

export type SuperAgentStore = ReturnType<typeof useSuperAgent>;
