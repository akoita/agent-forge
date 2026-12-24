import { useCallback, useEffect, useMemo, useState } from "react";

/** How long a status message stays before the bar goes quiet again. */
export const STATUS_MS = 6000;
/** Messages that describe a lasting state stay until another replaces them. */
const LASTING = /^(Disconnected|Connection failed)/;

/** The status-bar message and the dismissible error banner every domain reports to. */
export interface Notices {
  statusMessage: string;
  errorBanner: string;
  setStatus: (message: string) => void;
  setError: (message: string) => void;
  clearError: () => void;
  /** Show `err`'s message, or `fallback` when it is not an Error. */
  reportError: (err: unknown, fallback: string) => void;
}

export function useNotices(): Notices {
  const [statusMessage, setStatus] = useState("Disconnected");
  useEffect(() => {
    if (!statusMessage || LASTING.test(statusMessage)) return undefined;
    const timer = setTimeout(() => setStatus(""), STATUS_MS);
    return () => clearTimeout(timer);
  }, [statusMessage]);
  const [errorBanner, setError] = useState("");
  const clearError = useCallback(() => setError(""), []);
  const reportError = useCallback((err: unknown, fallback: string) => {
    setError(err instanceof Error ? err.message : fallback);
  }, []);
  return useMemo(
    () => ({ statusMessage, errorBanner, setStatus, setError, clearError, reportError }),
    [statusMessage, errorBanner, clearError, reportError],
  );
}
