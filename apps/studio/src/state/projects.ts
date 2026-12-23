import { useCallback, useMemo, useRef, useState } from "react";
import type { ProjectEntry, ProjectsResponse, WorkspaceTransport } from "../types/workspace";

/** The latest check a project's agent ran, as evidence of where its work stands. */
export interface ProjectProof {
  status: "passed" | "failed" | "running";
  command: string;
}

/** What a project's agents are doing and what they have proven, shown on its tab. */
export interface ProjectActivity {
  /** Sessions with a turn in progress. */
  running: number;
  /** Requests waiting for the user's approval. */
  waiting: number;
  /** Title of the conversation on screen in that project. */
  session: string;
  /** The open conversation's latest check, or null before it ran one. */
  proof: ProjectProof | null;
  /** Changed files waiting for review. */
  toReview: number;
}

function sameActivity(a: ProjectActivity, b: ProjectActivity): boolean {
  return (
    a.running === b.running &&
    a.waiting === b.waiting &&
    a.session === b.session &&
    a.toReview === b.toReview &&
    a.proof?.status === b.proof?.status &&
    a.proof?.command === b.proof?.command
  );
}

/**
 * The multi-project shell as each project's view sees it. Studio keeps every
 * open project mounted, so its sessions, running agents and editor tabs stay
 * alive while another project is on screen.
 */
export interface ProjectHost {
  /** Open projects, oldest first. */
  projects: ProjectEntry[];
  /** Recently used folders that are not open, newest first. */
  recent: ProjectEntry[];
  /** Root of the project on screen. */
  active: string;
  activity: Readonly<Record<string, ProjectActivity>>;
  /** Show an open project. */
  select(root: string): void;
  /** Open a folder as a project (or show it, if open) and switch to it. */
  open(path: string, create?: boolean): Promise<string>;
  /** Show a new conversation that belongs to no project; absent when the bridge cannot. */
  startScratch?(): Promise<void>;
  /** Counts `startScratch` calls, so the scratch view knows to start a conversation. */
  scratchStarts: number;
  /** Open the folder a conversation moved to, and show that conversation there. */
  openSession(root: string, sessionId: string): Promise<void>;
  /** The latest conversation to show, for the view of its project. */
  sessionRequest: SessionRequest | null;
  /** Close an open project. */
  close(root: string): Promise<void>;
  /** Reload the project list from the bridge. */
  refresh(): Promise<ProjectsResponse>;
  /** A project view reports what its agents are doing. */
  report(root: string, activity: ProjectActivity): void;
  /** The tab signed out: forget every project view. */
  disconnected(): void;
}

/** Ask the view of project `root` to show a conversation; `id` tells two requests apart. */
export interface SessionRequest {
  id: number;
  root: string;
  sessionId: string;
}

const EMPTY: ProjectsResponse = { projects: [], defaultProject: null, recent: [] };

function pickActive(list: ProjectsResponse, current: string, prefer?: string): string {
  const roots = list.projects.map((p) => p.root);
  if (prefer && roots.includes(prefer)) return prefer;
  if (roots.includes(current)) return current;
  return list.defaultProject ?? roots[roots.length - 1] ?? "";
}

/**
 * Open projects for one Studio tab, and one workspace client per project.
 * Returns `null` when the transport cannot scope requests to a project.
 */
export function useProjectShell(base: WorkspaceTransport) {
  const supported = Boolean(base.forProject && base.listProjects && base.openWorkspace && base.closeProject);
  const [list, setList] = useState<ProjectsResponse>(EMPTY);
  const [active, setActive] = useState("");
  const [activity, setActivity] = useState<Record<string, ProjectActivity>>({});
  const [scratchStarts, setScratchStarts] = useState(0);
  const [sessionRequest, setSessionRequest] = useState<SessionRequest | null>(null);
  const requestCount = useRef(0);
  const clients = useRef(new Map<string, WorkspaceTransport>());

  const apply = useCallback((next: ProjectsResponse, prefer?: string) => {
    setList(next);
    setActive((current) => pickActive(next, current, prefer));
    const open = new Set(next.projects.map((p) => p.root));
    for (const root of clients.current.keys()) {
      if (!open.has(root)) clients.current.delete(root);
    }
    setActivity((prev) => Object.fromEntries(Object.entries(prev).filter(([root]) => open.has(root))));
  }, []);

  /** The bridge's project list; a bridge without the route has the one folder it opened. */
  const fetchList = useCallback(async (): Promise<ProjectsResponse> => {
    try {
      return (await base.listProjects?.()) ?? EMPTY;
    } catch {
      const root = base.getWorkspaceRoot?.() ?? "";
      const name = root.split(/[\\/]/).filter(Boolean).pop() ?? root;
      return root ? { projects: [{ root, name }], defaultProject: root, recent: [] } : EMPTY;
    }
  }, [base]);

  const refresh = useCallback(async () => {
    const next = await fetchList();
    apply(next);
    return next;
  }, [apply, fetchList]);

  const open = useCallback(
    async (path: string, create = false) => {
      if (!base.openWorkspace) throw new Error("This bridge cannot open folders.");
      const root = await base.openWorkspace(path, create);
      apply(await fetchList(), root);
      return root;
    },
    [apply, base, fetchList],
  );

  const startScratch = useCallback(async () => {
    if (!base.openScratch) return;
    const root = await base.openScratch();
    const next = await fetchList();
    setScratchStarts((count) => count + 1);
    apply(next, root);
  }, [apply, base, fetchList]);

  const openSession = useCallback(
    async (path: string, sessionId: string) => {
      const root = await open(path);
      requestCount.current += 1;
      setSessionRequest({ id: requestCount.current, root, sessionId });
    },
    [open],
  );

  const close = useCallback(
    async (root: string) => {
      if (!base.closeProject) return;
      setSessionRequest((last) => (last?.root === root ? null : last));
      apply(await base.closeProject(root));
    },
    [apply, base],
  );

  const report = useCallback((root: string, next: ProjectActivity) => {
    setActivity((prev) => {
      const old = prev[root];
      if (old && sameActivity(old, next)) return prev;
      return { ...prev, [root]: next };
    });
  }, []);

  const disconnected = useCallback(() => {
    clients.current.clear();
    setList(EMPTY);
    setActive("");
    setActivity({});
  }, []);

  const clientFor = useCallback(
    (root: string): WorkspaceTransport => {
      let client = clients.current.get(root);
      if (!client) {
        client = base.forProject?.(root) ?? base;
        clients.current.set(root, client);
      }
      return client;
    },
    [base],
  );

  const host = useMemo<ProjectHost>(
    () => ({
      projects: list.projects,
      recent: list.recent,
      active,
      activity,
      select: setActive,
      open,
      startScratch: base.openScratch ? startScratch : undefined,
      scratchStarts,
      openSession,
      sessionRequest,
      close,
      refresh,
      report,
      disconnected,
    }),
    [active, activity, base, close, disconnected, list, open, openSession, refresh, report, scratchStarts, sessionRequest, startScratch],
  );

  return supported ? { host, clientFor } : null;
}
