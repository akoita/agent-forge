import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useAcpSession } from "../hooks/useAcpSession";
import type { ACPTransport } from "../types/acp";
import type {
  PendingDiffItem,
  SuperThread,
  SuperThreadDetail,
  SwarmDetailResponse,
  SwarmsResponse,
  OnReady,
  ThreadNetwork,
  ThreadIntegration,
  ThreadsResponse,
  WorkspaceTransport,
} from "../types/workspace";
import type { Notices } from "./notices";

/** How often the threads list refreshes while a thread works, and while all are idle. */
const THREADS_POLL_ACTIVE_MS = 1500;
const THREADS_POLL_IDLE_MS = 8000;
/** How often open pull requests are checked on GitHub. */
const PR_POLL_MS = 60000;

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
  const reauthenticate = useMemo(() => client.reauthenticate?.bind(client), [client]);
  const session = useAcpSession({ acp, onTurnCompleted: reloadWorkspace, role: "supervisor", reauthenticate });
  const [threads, setThreads] = useState<ThreadsResponse | null>(null);
  const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null);
  const [detail, setDetail] = useState<SuperThreadDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [diffs, setDiffs] = useState<PendingDiffItem[]>([]);
  const [swarms, setSwarms] = useState<SwarmsResponse | null>(null);
  const [selectedSwarmId, setSelectedSwarmId] = useState<string | null>(null);
  const [swarmDetail, setSwarmDetail] = useState<SwarmDetailResponse | null>(null);
  const startedFor = useRef<string | null>(null);
  const { setStatus, setError, reportError } = notices;

  const load = useCallback(async () => {
    if (!client.listThreads) return;
    try {
      setThreads(await client.listThreads());
    } catch {
      // The list refreshes on its own; a missed poll is not worth a banner.
    }
    if (!client.listSwarms) return;
    try {
      setSwarms(await client.listSwarms());
    } catch {
      // Same as the threads: the next poll tries again.
    }
  }, [client]);

  const loadSwarm = useCallback(
    async (swarmId: string) => {
      if (!client.getSwarm) return;
      try {
        setSwarmDetail(await client.getSwarm(swarmId));
      } catch (err) {
        reportError(err, "Failed to load the swarm.");
      }
    },
    [client, reportError],
  );

  /** Run one swarm action with the busy flag, then refresh the swarm and the lists. */
  const runSwarmAction = useCallback(
    async (swarmId: string, call: (() => Promise<SwarmDetailResponse>) | undefined, done: string) => {
      if (!call) return;
      setBusy(true);
      setError("");
      try {
        const next = await call();
        setSwarmDetail(next);
        setStatus(done);
        if (next.swarm.state === "integrated") await reloadWorkspace();
        await load();
      } catch (err) {
        reportError(err, "The swarm action failed.");
        await loadSwarm(swarmId);
      } finally {
        setBusy(false);
      }
    },
    [load, loadSwarm, reloadWorkspace, reportError, setError, setStatus],
  );

  const chooseSwarmMember = useCallback(
    (swarmId: string, threadId: string) =>
      void runSwarmAction(
        swarmId,
        client.selectSwarmMember ? () => client.selectSwarmMember!(swarmId, threadId) : undefined,
        "Member chosen. Merge it when you are ready.",
      ),
    [client, runSwarmAction],
  );
  const integrateSwarm = useCallback(
    (swarmId: string) =>
      void runSwarmAction(
        swarmId,
        client.integrateSwarm ? () => client.integrateSwarm!(swarmId) : undefined,
        "Merged the chosen member into your branch",
      ),
    [client, runSwarmAction],
  );
  const cancelSwarm = useCallback(
    (swarmId: string) =>
      void runSwarmAction(
        swarmId,
        client.cancelSwarm ? () => client.cancelSwarm!(swarmId) : undefined,
        "Swarm stopped",
      ),
    [client, runSwarmAction],
  );

  /** Turn swarms on or off for the open folder. */
  const setSwarmsEnabled = useCallback(
    async (enabled: boolean) => {
      if (!client.setSwarmsEnabled) return;
      try {
        setSwarms(await client.setSwarmsEnabled(enabled));
        setStatus(enabled ? "Swarms on for this folder" : "Swarms off for this folder");
      } catch (err) {
        reportError(err, "Failed to change the swarm setting.");
      }
    },
    [client, reportError, setStatus],
  );
  /** Open a swarm's compare view, or close it with `null`. Opening one closes an open thread. */
  const selectSwarm = useCallback((swarmId: string | null) => {
    setSelectedSwarmId(swarmId);
    if (swarmId) setSelectedThreadId(null);
  }, []);
  const selectThread = useCallback((threadId: string | null) => {
    setSelectedThreadId(threadId);
    if (threadId) setSelectedSwarmId(null);
  }, []);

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
  /** Allow or decline a running thread's request to reach named hosts (ADR-055). */
  const answerHostRequest = useCallback(
    (threadId: string, allow: boolean, requestId: string) => {
      const answer = client.answerHostRequest;
      if (!answer) return;
      void runAction(
        threadId,
        (id) => answer.call(client, id, allow, requestId),
        allow ? "The thread can reach that host until its run ends" : "The thread will go on without that host",
      );
    },
    [client, runAction],
  );
  /** Answer a Needs you item, then refresh the list (#564). */
  const resolveInbox = useCallback(
    async (itemId: string, decision: "approve" | "reject", done: string) => {
      if (!client.resolveInboxItem) return;
      setBusy(true);
      setError("");
      try {
        setThreads(await client.resolveInboxItem(itemId, decision));
        setStatus(done);
        await reloadWorkspace();
      } catch (err) {
        reportError(err, "The Super-Agent could not take that answer.");
      } finally {
        setBusy(false);
      }
    },
    [client, reloadWorkspace, reportError, setError, setStatus],
  );

  /** Start a thread that fixes a failed whole check, and open it. */
  const fixInbox = useCallback(
    async (itemId: string) => {
      if (!client.fixInboxItem) return;
      setBusy(true);
      setError("");
      try {
        const next = await client.fixInboxItem(itemId);
        setThreads(next);
        if (next.thread) {
          setSelectedThreadId(next.thread.id);
          await loadDetail(next.thread.id);
        }
        setStatus("A thread is fixing the check");
      } catch (err) {
        reportError(err, "The fix thread could not start.");
      } finally {
        setBusy(false);
      }
    },
    [client, loadDetail, reportError, setError, setStatus],
  );

  const cancel = useCallback(
    (threadId: string) => void runAction(threadId, client.cancelThread, "Thread stopped"),
    [client, runAction],
  );
  const integrate = useCallback(
    async (threadId: string) => {
      if (!client.integrateThread) return;
      setBusy(true);
      setError("");
      try {
        const next = await client.integrateThread(threadId);
        setThreads(next);
        if (next.thread?.status === "merged") {
          setStatus("Merged into your branch");
          await reloadWorkspace();
        } else if (next.thread?.integration) {
          setStatus("Not merged. The thread says why.");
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

  /** Start a failed or stopped thread again, as a new thread on the current model. */
  const retry = useCallback(
    async (threadId: string, model?: string, fresh?: boolean) => {
      if (!client.retryThread) return;
      setBusy(true);
      setError("");
      try {
        const next = await client.retryThread(threadId, fresh ? { model, fresh } : { model });
        setThreads(next);
        const id = next.thread?.id ?? threadId;
        setSelectedThreadId(id);
        setStatus(model ? `Running again on ${model}` : "The thread is running again");
        await loadDetail(id);
      } catch (err) {
        reportError(err, "The thread could not be retried.");
      } finally {
        setBusy(false);
      }
    },
    [client, loadDetail, reportError, setError, setStatus],
  );

  /** Push the thread's branch and open a pull request; the checkout is not touched. */
  const openPullRequest = useCallback(
    async (threadId: string) => {
      if (!client.openThreadPullRequest) return;
      setBusy(true);
      setError("");
      try {
        const next = await client.openThreadPullRequest(threadId);
        setThreads(next);
        setStatus(next.thread?.pr_url ? "Pull request opened" : "Pull request requested");
        await loadDetail(threadId);
      } catch {
        // The thread shows why, next to its buttons; no second banner.
        setStatus("No pull request. The thread says why.");
        await load();
        await loadDetail(threadId);
      } finally {
        setBusy(false);
      }
    },
    [client, load, loadDetail, setError, setStatus],
  );

  /** Bring a thread's change into your files as uncommitted edits, merged with yours. */
  const apply = useCallback(
    async (threadId: string, paths?: string[], markers?: boolean) => {
      if (!client.applyThread) return;
      setBusy(true);
      setError("");
      try {
        const next = await client.applyThread(threadId, paths, markers);
        setThreads(next);
        if (next.thread?.integration) {
          setStatus("Not applied. The thread says why.");
        } else {
          setStatus(
            markers
              ? "Applied with conflict markers. Fix the marked lines, then commit."
              : paths
                ? `Applied ${paths.join(", ")} to your files`
                : "Applied to your files, not committed",
          );
          if (paths) {
            const ids = new Set(paths.map((p) => `super:${threadId}:${p}`));
            setDiffs((prev) => prev.map((d) => (ids.has(d.id) ? { ...d, applied: true } : d)));
          }
          await reloadWorkspace();
        }
        await loadDetail(threadId);
      } catch (err) {
        reportError(err, "The thread's change could not be applied.");
      } finally {
        setBusy(false);
      }
    },
    [client, loadDetail, reloadWorkspace, reportError, setError, setStatus],
  );

  /** Have a thread merge your current files into its work and resolve the clash. */
  const resolve = useCallback(
    async (threadId: string) => {
      if (!client.resolveThread) return;
      setBusy(true);
      setError("");
      try {
        setThreads(await client.resolveThread(threadId));
        setStatus("The thread is resolving the clash with your files.");
        await loadDetail(threadId);
      } catch (err) {
        reportError(err, "The thread could not start resolving the clash.");
      } finally {
        setBusy(false);
      }
    },
    [client, loadDetail, reportError, setError, setStatus],
  );

  /** Fast-forward your branch from origin, after a thread's pull request merged. */
  const pull = useCallback(async () => {
    if (!client.pullBranch) return;
    setBusy(true);
    setError("");
    try {
      const next = await client.pullBranch();
      setThreads(next);
      setStatus(next.summary || "Pulled");
      await reloadWorkspace();
    } catch (err) {
      reportError(err, "Could not pull.");
    } finally {
      setBusy(false);
    }
  }, [client, reloadWorkspace, reportError, setError, setStatus]);

  /** Turn a plain folder into a git repository, so Merge and pull requests work too. */
  const makeGitRepository = useCallback(async () => {
    if (!client.makeGitRepository) return;
    setBusy(true);
    setError("");
    try {
      const next = await client.makeGitRepository();
      setThreads(next);
      setStatus(next.summary || "This folder is now a git repository");
      await reloadWorkspace();
    } catch (err) {
      reportError(err, "Could not make this folder a git repository.");
    } finally {
      setBusy(false);
    }
  }, [client, reloadWorkspace, reportError, setError, setStatus]);

  const saveSettings = useCallback(
    async (verifyCommand: string | null, onReady?: OnReady, network?: ThreadNetwork) => {
      if (!client.updateThreadSettings) return;
      setError("");
      try {
        setThreads(await client.updateThreadSettings({ verifyCommand, onReady, network }));
        setStatus("Thread settings saved");
      } catch (err) {
        reportError(err, "Failed to save thread settings.");
      }
    },
    [client, reportError, setError, setStatus],
  );

  const reviewThreadDiff = useCallback(
    async (thread: Pick<SuperThread, "id" | "title"> & { status?: SuperThread["status"] }) => {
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
          // A merged thread's change is already in the branch; it is shown, not applied again.
          applied: thread.status === "merged",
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
    ) ||
    (swarms?.swarms ?? []).some((s) => s.state === "running");
  useEffect(() => {
    if (!workspaceRoot || !client.listThreads) return undefined;
    const timer = window.setInterval(() => void load(), active ? THREADS_POLL_ACTIVE_MS : THREADS_POLL_IDLE_MS);
    return () => window.clearInterval(timer);
  }, [active, client, load, workspaceRoot]);

  // Open pull requests: check GitHub now and then, so a merge there offers Pull here.
  const openPrs = (threads?.threads ?? []).some((t) => t.pr_url && t.pr_state !== "merged" && t.status !== "merged");
  useEffect(() => {
    if (!workspaceRoot || !openPrs || !client.refreshThreadPullRequests) return undefined;
    const check = async () => {
      try {
        setThreads(await client.refreshThreadPullRequests!());
      } catch {
        // GitHub may be unreachable; the next check tries again.
      }
    };
    void check();
    const timer = window.setInterval(() => void check(), PR_POLL_MS);
    const onFocus = () => void check();
    window.addEventListener("focus", onFocus);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", onFocus);
    };
  }, [client, openPrs, workspaceRoot]);

  // Coming back to Studio, for example after committing in a terminal: refresh at once,
  // so Merge reflects the folder as it is now.
  useEffect(() => {
    if (!workspaceRoot || !client.listThreads) return undefined;
    const onFocus = () => void load();
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [client, load, workspaceRoot]);

  // The open thread follows its list row: refetch its detail whenever the row changes.
  const row = threads?.threads.find((t) => t.id === selectedThreadId);
  const rowStamp = row
    ? `${row.updated_at}|${row.steps}|${row.status}|${row.current_step}|${row.merge_blocked ?? ""}|${row.pr_url ?? ""}`
    : "";
  useEffect(() => {
    if (selectedThreadId) void loadDetail(selectedThreadId);
    else setDetail(null);
  }, [loadDetail, selectedThreadId, rowStamp]);

  // The open swarm follows its list row the same way.
  const swarmRow = swarms?.swarms.find((s) => s.id === selectedSwarmId);
  const swarmStamp = swarmRow
    ? `${swarmRow.state}|${swarmRow.usage.cost_usd}|${JSON.stringify(swarmRow.counts)}|${swarmRow.selection.thread_id ?? ""}`
    : "";
  useEffect(() => {
    if (selectedSwarmId) void loadSwarm(selectedSwarmId);
    else setSwarmDetail(null);
  }, [loadSwarm, selectedSwarmId, swarmStamp]);

  const { reset: resetSession } = session;
  const reset = useCallback(() => {
    setThreads(null);
    setSelectedThreadId(null);
    setDetail(null);
    setDiffs([]);
    setSwarms(null);
    setSelectedSwarmId(null);
    setSwarmDetail(null);
    resetSession();
    startedFor.current = null;
  }, [resetSession]);

  const counts = threads?.counts ?? {};
  /** Merges that did not happen, or happened with a note, by thread. */
  const integrations: Record<string, ThreadIntegration> = {};
  for (const t of threads?.threads ?? []) if (t.integration) integrations[t.id] = t.integration;
  return {
    session,
    threads: threads?.threads ?? [],
    counts,
    /** Threads with a worker on them, for the activity bar. */
    workingCount: (counts.running ?? 0) + (counts.checking ?? 0),
    waitingCount: (counts.needs_you ?? 0) + (threads?.inbox?.length ?? 0),
    /** Decisions the Super-Agent waits on that no thread card asks for. */
    inbox: threads?.inbox ?? [],
    settings: threads?.settings ?? null,
    /** Whether the folder is a git repo with a GitHub remote. */
    folder: threads?.folder ?? null,
    selectedThreadId,
    selectThread,
    swarms: swarms?.swarms ?? [],
    swarmsEnabled: swarms?.enabled ?? false,
    /** Whether the bridge answered the swarm list, so it can run swarms. */
    swarmsAvailable: swarms !== null,
    setSwarmsEnabled,
    selectedSwarmId,
    selectSwarm,
    swarmDetail: swarmDetail && swarmDetail.swarm.id === selectedSwarmId ? swarmDetail : null,
    chooseSwarmMember,
    integrateSwarm,
    cancelSwarm,
    detail,
    busy,
    diffs,
    integrations,
    load,
    open,
    approve,
    answerHostRequest,
    resolveInbox,
    fixInbox,
    retry,
    cancel,
    integrate,
    openPullRequest,
    apply,
    resolve,
    pull,
    makeGitRepository,
    message,
    saveSettings,
    reviewThreadDiff,
    reset,
  };
}

export type SuperAgentStore = ReturnType<typeof useSuperAgent>;
