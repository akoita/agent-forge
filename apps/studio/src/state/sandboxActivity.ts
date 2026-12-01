import { useCallback, useEffect, useRef, useState } from "react";
import type { PreviewTarget } from "../components/PreviewPane";
import type { BackgroundProcess, PreviewPort, WorkspaceTransport } from "../types/workspace";

const PREVIEW_POLL_MS = 4000;

interface SandboxDeps {
  client: WorkspaceTransport;
  active: boolean;
  setStatus: (message: string) => void;
  previewOpen: boolean;
  /** Show or hide the preview in the editor column. */
  setPreviewOpen: (open: boolean) => void;
}

/** Servers and background commands the agent started, and the app preview. */
export function useSandboxActivity({ client, active, setStatus, previewOpen, setPreviewOpen }: SandboxDeps) {
  const [ports, setPorts] = useState<PreviewPort[]>([]);
  const [processes, setProcesses] = useState<BackgroundProcess[]>([]);
  const [preview, setPreview] = useState<PreviewTarget | null>(null);
  const [tick, setTick] = useState(0);
  const previewOpenRef = useRef(previewOpen);
  previewOpenRef.current = previewOpen;
  const previewRef = useRef(preview);
  previewRef.current = preview;

  const openPreview = useCallback(
    async (target: PreviewPort, reason?: string) => {
      if (!client.forwardPreviewPort) return;
      try {
        // The bridge reuses a live listener, and replaces one whose sandbox restarted.
        const url = await client.forwardPreviewPort(target.port, target.sessionId);
        setPorts((prev) =>
          prev.map((p) => (p.port === target.port && p.sessionId === target.sessionId ? { ...p, url } : p)),
        );
        setPreview({ sessionId: target.sessionId, port: target.port, url });
        setPreviewOpen(true);
        setStatus(reason ?? `Previewing port ${target.port}`);
      } catch (error) {
        setStatus(`Could not open port ${target.port}: ${error instanceof Error ? error.message : String(error)}`);
      }
    },
    [client, setPreviewOpen, setStatus],
  );
  const openPreviewRef = useRef(openPreview);
  openPreviewRef.current = openPreview;

  const stopPort = useCallback(
    async (target: PreviewPort) => {
      if (!client.stopPreviewPort) return;
      try {
        await client.stopPreviewPort(target.port, target.sessionId);
        setStatus(`Stopped the server on port ${target.port}`);
      } catch (error) {
        setStatus(`Could not stop port ${target.port}: ${error instanceof Error ? error.message : String(error)}`);
      }
      setTick((t) => t + 1);
    },
    [client, setStatus],
  );

  const stopProcess = useCallback(
    async (target: BackgroundProcess) => {
      if (!client.stopProcess) return;
      try {
        await client.stopProcess(target.sessionId, target.processId);
        setStatus(`Stopped ${target.command}`);
      } catch (error) {
        setStatus(`Could not stop ${target.command}: ${error instanceof Error ? error.message : String(error)}`);
      }
      setTick((t) => t + 1);
    },
    [client, setStatus],
  );

  const loadLog = useCallback(
    (target: BackgroundProcess) =>
      client.readProcessLog
        ? client.readProcessLog(target.sessionId, target.processId)
        : Promise.reject(new Error("This bridge cannot read process logs.")),
    [client],
  );

  useEffect(() => {
    const list = client.listSandboxActivity
      ? client.listSandboxActivity.bind(client)
      : client.listPreviewPorts
        ? async () => ({ ports: await client.listPreviewPorts!(), processes: [] })
        : null;
    if (!active || !list) {
      setPorts([]);
      setProcesses([]);
      setPreview(null);
      setPreviewOpen(false);
      return;
    }
    let cancelled = false;
    // Ports already running when Studio connects are listed but not opened.
    let seen: Set<string> | null = null;
    const refresh = (): void => {
      if (typeof document !== "undefined" && document.hidden) return;
      void list()
        .then(({ ports: nextPorts, processes: procs }) => {
          if (cancelled) return;
          setPorts((prev) => (JSON.stringify(prev) === JSON.stringify(nextPorts) ? prev : nextPorts));
          setProcesses((prev) => (JSON.stringify(prev) === JSON.stringify(procs) ? prev : procs));
          const keys = new Set(nextPorts.map((p) => `${p.sessionId}:${p.port}`));
          const current = previewRef.current;
          if (current && !keys.has(`${current.sessionId}:${current.port}`)) {
            setPreview(null);
            setPreviewOpen(false);
            setStatus(`The server on port ${current.port} stopped`);
          }
          const fresh = seen ? nextPorts.find((p) => !seen?.has(`${p.sessionId}:${p.port}`)) : undefined;
          seen = keys;
          if (fresh && !previewOpenRef.current) {
            void openPreviewRef.current(fresh, `The agent started a server on port ${fresh.port}. Showing its preview.`);
          }
        })
        .catch(() => {
          // The next poll retries; a bridge without preview support shows no chips.
        });
    };
    refresh();
    const timer = setInterval(refresh, PREVIEW_POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [client, active, tick, setPreviewOpen, setStatus]);

  const runningCount = processes.filter((p) => p.running).length;
  return { ports, processes, runningCount, preview, openPreview, stopPort, stopProcess, loadLog };
}

export type SandboxActivity = ReturnType<typeof useSandboxActivity>;
