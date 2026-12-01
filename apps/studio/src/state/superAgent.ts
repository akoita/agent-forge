import { useCallback, useEffect, useRef, useState } from "react";
import { useAcpSession } from "../hooks/useAcpSession";
import type { ACPTransport } from "../types/acp";
import type {
  PendingDiffItem,
  SuperThread,
  SuperThreadDetail,
  ThreadIntegration,
  ThreadsResponse,
  WorkspaceTransport,
} from "../types/workspace";
import type { Notices } from "./notices";

/** How often the threads list refreshes while a thread works, and while all are idle. */
const THREADS_POLL_ACTIVE_MS = 1500;
const THREADS_POLL_IDLE_MS = 8000;

interface SuperAgentDeps {
  client: WorkspaceTransport;
  /** The Super-Agent chat's own connection, so its turns never block the Agent's. */
  acp: ACPTransport;
  notices: Notices;
  reloadWorkspace: () => Promise<void>;
  /** The open folder; threads load and poll only while one is open. */
  workspaceRoot: string;
  /** Show a thread's branch diff in the review pane. */
  reviewDiff: (firstId: string) => void;
}

type ThreadAction = (threadId: string) => Promise<ThreadsResponse>;

/** The Super-Agent chat, its worker threads, and the calls that steer them. */
export function useSuperAgent({ client, acp, notices, reloadWorkspace, workspaceRoot, reviewDiff }: SuperAgentDeps) {
  const session = useAcpSession({ acp, onTurnCompleted: reloadWorkspace, role: "supervisor" });
  const [threads, setThreads] = useState<ThreadsResponse | null>(null);
  const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null);
  const [detail, setDetail] = useState<SuperThreadDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [diffs, setDiffs] = useState<PendingDiffItem[]>([]);
  /** Integrate calls that did not merge, or merged with a note, by thread. */
  const [integrations, setIntegrations] = useState<Record<string, ThreadIntegration>>({});
  const startedFor = useRef<string | null>(null);
  const { setStatus, setError, reportError } = notices;

  const load = useCallback(async () => {
    if (!client.listThreads) return;
    try {
      setThreads(await client.listThreads());
    } catch {
      // The list refreshes on its own; a missed poll is not worth a banner.
    }
  }, [client]);

  const loadDetail = useCallback(
    async (threadId: string) => {
      if (!client.getThread) return;
      try {
        setDetail(await client.getThread(threadId));
      } catch (err) {
        reportError(err, "Failed to load the thread.");
      }
    },
    [client, reportError],
  );

  /** Start, or resume, the Super-Agent conversation for the open folder once. */
  const { startSessionFlow, setAgentError } = session;
  const ensureSession = useCallback(() => {
    if (!workspaceRoot || startedFor.current === workspaceRoot) return;
    startedFor.current = workspaceRoot;
    startSessionFlow(workspaceRoot).catch((err: unknown) => {
      startedFor.current = null;
      setAgentError(err instanceof Error ? err.message : "Failed to start the Super-Agent.");
    });
  }, [setAgentError, startSessionFlow, workspaceRoot]);

  /** Opening the panel: refresh threads and make sure the conversation is there. */
  const open = useCallback(() => {
    void load();
    ensureSession();
  }, [ensureSession, load]);

  /** Run one thread action with the busy flag, then refresh the list and the open thread. */
  const runAction = useCallback(
    async (threadId: string, action: ThreadAction | undefined, done: string) => {
      if (!action) return;
      setBusy(true);
      setError("");
      try {
        setThreads(await action.call(client, threadId));
        setStatus(done);
        await loadDetail(threadId);
      } catch (err) {
        reportError(err, "The thread action failed.");
      } finally {
        setBusy(false);
      }
    },
    [client, loadDetail, reportError, setError, setStatus],
  );

  const approve = useCallback(
    (threadId: string) => void runAction(threadId, client.approveThread, "The thread is running"),
    [client, runAction],
  );
  const cancel = useCallback(
    (threadId: string) => void runAction(threadId, client.cancelThread, "Thread stopped"),
    [client, runAction],
  );
  const integrate = useCallback(
    async (threadId: string, stashChanges = false) => {
      if (!client.integrateThread) return;
      setBusy(true);
      setError("");
      try {
        const next = await client.integrateThread(threadId, { stashChanges });
        setThreads(next);
        const note = next.thread?.integration;
        setIntegrations((prev) => {
          const rest = { ...prev };
          delete rest[threadId];
          return note ? { ...rest, [threadId]: note } : rest;
        });
        if (next.thread?.status === "merged") {
          setStatus(note ? "Thread merged, with a note about your changes" : "Thread merged into your branch");
          await reloadWorkspace();
        } else if (note) {
          setStatus("Not merged yet. The thread says why and what to do.");
        }
        await loadDetail(threadId);
      } catch (err) {
        reportError(err, "The thread could not be integrated.");
      } finally {
        setBusy(false);
      }
    },
    [client, loadDetail, reloadWorkspace, reportError, setError, setStatus],
  );

  const message = useCallback(
    async (threadId: string, text: string) => {
      if (!client.messageThread) return;
      setBusy(true);
      setError("");
      try {
        const next = await client.messageThread(threadId, text);
        setThreads(next);
        const outcome = next.thread?.outcome;
        if (outcome === "new_thread" && next.thread) {
          setSelectedThreadId(next.thread.id);
          setStatus("That thread had ended, so a follow-up thread started");
          await loadDetail(next.thread.id);
        } else {
          setStatus(outcome === "queued" ? "Message queued for the thread" : "Message sent");
          await loadDetail(threadId);
        }
      } catch (err) {
        reportError(err, "Failed to message the thread.");
      } finally {
        setBusy(false);
      }
    },
    [client, loadDetail, reportError, setError, setStatus],
  );

  const saveSettings = useCallback(
    async (verifyCommand: string | null) => {
      if (!client.updateThreadSettings) return;
      setError("");
      try {
        setThreads(await client.updateThreadSettings({ verifyCommand }));
        setStatus(verifyCommand ? `Threads are checked with ${verifyCommand}` : "Thread check reset");
      } catch (err) {
        reportError(err, "Failed to save thread settings.");
      }
    },
    [client, reportError, setError, setStatus],
  );

  const reviewThreadDiff = useCallback(
    async (thread: Pick<SuperThread, "id" | "title">) => {
      if (!client.getSuperTicketDiff) return;
      setBusy(true);
      try {
        const resp = await client.getSuperTicketDiff(thread.id);
        const mapped: PendingDiffItem[] = resp.files.map((file) => ({
          id: `super:${thread.id}:${file.path}`,
          toolCallId: thread.id,
          title: thread.title,
          path: file.path,
          oldText: file.oldText,
          newText: file.newText,
          applied: false,
        }));
        if (mapped.length === 0) {
          setStatus(`No changes found for ${thread.title}`);
          return;
        }
        const ids = new Set(mapped.map((m) => m.id));
        setDiffs((prev) => [...prev.filter((item) => !ids.has(item.id)), ...mapped]);
        reviewDiff(mapped[0].id);
      } catch (err) {
        reportError(err, `Failed to load the diff for ${thread.title}`);
      } finally {
        setBusy(false);
      }
    },
    [client, reportError, reviewDiff, setStatus],
  );

  // Keep thread states fresh: fast while a thread or the Super-Agent works, slow otherwise.
  const active =
    session.promptRunning ||
    (threads?.threads ?? []).some(
      (t) => t.live || t.status === "running" || t.status === "checking" || t.status === "queued",
    );
  useEffect(() => {
    if (!workspaceRoot || !client.listThreads) return undefined;
    const timer = window.setInterval(() => void load(), active ? THREADS_POLL_ACTIVE_MS : THREADS_POLL_IDLE_MS);
    return () => window.clearInterval(timer);
  }, [active, client, load, workspaceRoot]);

  // The open thread follows its list row: refetch its detail whenever the row changes.
  const row = threads?.threads.find((t) => t.id === selectedThreadId);
  const rowStamp = row ? `${row.updated_at}|${row.steps}|${row.status}|${row.current_step}` : "";
  useEffect(() => {
    if (selectedThreadId) void loadDetail(selectedThreadId);
    else setDetail(null);
  }, [loadDetail, selectedThreadId, rowStamp]);

  const { reset: resetSession } = session;
  const reset = useCallback(() => {
    setThreads(null);
    setSelectedThreadId(null);
    setDetail(null);
    setDiffs([]);
    setIntegrations({});
    resetSession();
    startedFor.current = null;
  }, [resetSession]);

  const counts = threads?.counts ?? {};
  return {
    session,
    threads: threads?.threads ?? [],
    counts,
    /** Threads with a worker on them, for the activity bar. */
    workingCount: (counts.running ?? 0) + (counts.checking ?? 0),
    waitingCount: counts.needs_you ?? 0,
    settings: threads?.settings ?? null,
    selectedThreadId,
    selectThread: setSelectedThreadId,
    detail,
    busy,
    diffs,
    integrations,
    load,
    open,
    approve,
    cancel,
    integrate,
    message,
    saveSettings,
    reviewThreadDiff,
    reset,
  };
}

export type SuperAgentStore = ReturnType<typeof useSuperAgent>;
