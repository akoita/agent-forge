import { useCallback, useEffect, useRef, useState } from "react";
import type { SandboxImageClient, SandboxImageStatus } from "../types/workspace";

const POLL_MS = 1000;

interface SandboxImageBuildProps {
  image: string;
  client: SandboxImageClient;
  /** Called once the image is built, to run the failed turn again. */
  onBuilt?: () => void;
  /** Called with the final status once the image is ready, before ``onBuilt``. */
  onReady?: (status: SandboxImageStatus) => void;
  /** Whether the card's own "Build" button was pressed. */
  start: boolean;
}

/** Build a missing sandbox image from the error card and show its progress. */
export function SandboxImageBuild({ image, client, onBuilt, onReady, start }: SandboxImageBuildProps) {
  const [status, setStatus] = useState<SandboxImageStatus | null>(null);
  const [error, setError] = useState("");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const builtRef = useRef(onBuilt);
  builtRef.current = onBuilt;
  const readyRef = useRef(onReady);
  readyRef.current = onReady;

  const poll = useCallback(() => {
    timer.current = setTimeout(async () => {
      try {
        const next = await client.getSandboxImage(image);
        setStatus(next);
        if (next.state === "building") {
          poll();
        } else if (next.state === "done") {
          readyRef.current?.(next);
          builtRef.current?.();
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    }, POLL_MS);
  }, [client, image]);

  // Pick up a build that is already running, for example after a reload.
  useEffect(() => {
    let live = true;
    client
      .getSandboxImage(image)
      .then((current) => {
        if (!live) return;
        if (current.state === "building") {
          setStatus(current);
          poll();
        }
      })
      .catch(() => undefined);
    return () => {
      live = false;
      if (timer.current) clearTimeout(timer.current);
    };
  }, [client, image, poll]);

  const started = useRef(false);
  useEffect(() => {
    if (!start || started.current) return;
    started.current = true;
    setError("");
    client
      .buildSandboxImage(image)
      .then((next) => {
        setStatus(next);
        poll();
      })
      .catch((err: unknown) => setError(err instanceof Error ? err.message : String(err)));
  }, [start, client, image, poll]);

  if (error) {
    return (
      <p className="image-build image-build-failed" role="status">
        Studio could not build <code>{image}</code>: {error}
      </p>
    );
  }
  if (!status || status.state === "idle") return null;

  const { step, totalSteps } = status;
  const seconds = status.elapsedSeconds !== null ? Math.round(status.elapsedSeconds) : null;
  return (
    <div className="image-build" role="status" aria-live="polite">
      {status.state === "building" ? (
        <>
          <div className="image-build-line">
            {status.source === "pull" ? "Downloading" : "Building"} <code>{image}</code>
            {totalSteps ? ` · step ${step} of ${totalSteps}` : " · starting"}
            {seconds !== null ? ` · ${seconds} s` : null}
          </div>
          <progress max={totalSteps || 1} value={totalSteps ? Math.max(step - 1, 0) : undefined} />
          {status.current ? <div className="image-build-step">{status.current}</div> : null}
        </>
      ) : status.state === "done" ? (
        <div className="image-build-line">
          Built <code>{image}</code>
          {seconds !== null ? ` in ${seconds} s` : null}. Trying again…
        </div>
      ) : (
        <div className="image-build-line image-build-failed">
          The build failed: {status.error || "Docker stopped the build."}
        </div>
      )}
      {status.log.length ? (
        <details className="image-build-log">
          <summary>Build output</summary>
          <pre>{status.log.join("\n")}</pre>
        </details>
      ) : null}
    </div>
  );
}
