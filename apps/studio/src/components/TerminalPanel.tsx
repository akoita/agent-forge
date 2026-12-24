import "@xterm/xterm/css/xterm.css";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import { Eraser, RotateCw, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { WebSocketConstructor, WebSocketLike } from "../services/acpClient";
import type { ReauthResult } from "../types/workspace";
import { onThemeChange, readToken } from "../theme/theme";
import { TERMINAL_LINES } from "../utils/mentions";
import { clipboardKey } from "../utils/terminalClipboard";

/** xterm draws on a canvas, so it takes the palette from the tokens. */
function terminalTheme() {
  return {
    background: readToken("--terminal-bg"),
    foreground: readToken("--terminal-fg"),
    cursor: readToken("--terminal-cursor"),
    selectionBackground: readToken("--terminal-selection"),
  };
}

/** The last `TERMINAL_LINES` lines of the terminal, trailing blank lines dropped. */
export function terminalText(term: Terminal): string {
  const buffer = term.buffer.active;
  const lines: string[] = [];
  for (let i = 0; i < buffer.length; i += 1) {
    lines.push(buffer.getLine(i)?.translateToString(true) ?? "");
  }
  while (lines.length > 0 && !lines[lines.length - 1].trim()) lines.pop();
  return lines.slice(-TERMINAL_LINES).join("\n");
}

const FORBIDDEN_QUERY_KEY_PATTERN = /(^|[?&])(token|api_key|access_token|auth)=/i;

export function resolveDefaultTerminalWsUrl(): string {
  if (typeof window === "undefined" || !window.location) {
    return "ws://127.0.0.1:8765/ws/terminal";
  }
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}/ws/terminal`;
}

function assertSafeWsUrl(rawUrl: string): string {
  if (FORBIDDEN_QUERY_KEY_PATTERN.test(rawUrl)) {
    throw new Error("Credentials must never be passed in WebSocket URL query parameters.");
  }
  return rawUrl;
}

interface TerminalPanelProps {
  open: boolean;
  connected: boolean;
  wsUrl?: string;
  webSocketFactory?: WebSocketConstructor;
  onClose: () => void;
  /** Take the whole column, when nothing else is open in it. */
  fill?: boolean;
  /** Sign in again when the sign-in expired; the terminal then retries once by itself. */
  onReauthenticate?: () => Promise<ReauthResult>;
  /** Gets a reader for the visible output while the terminal is open, `null` once it closes. */
  onReadText?: (reader: (() => string) | null) => void;
}

export function TerminalPanel({
  open,
  connected,
  wsUrl,
  webSocketFactory,
  onClose,
  fill = false,
  onReauthenticate,
  onReadText,
}: TerminalPanelProps) {
  const onReadTextRef = useRef(onReadText);
  onReadTextRef.current = onReadText;
  const reauthRef = useRef(onReauthenticate);
  reauthRef.current = onReauthenticate;
  // One automatic retry per failure, so a bridge that is really gone does not loop.
  const retriedRef = useRef(false);
  const hostRef = useRef<HTMLDivElement | null>(null);
  const termRef = useRef<Terminal | null>(null);
  const fitRef = useRef<FitAddon | null>(null);
  const wsRef = useRef<WebSocketLike | null>(null);

  const [status, setStatus] = useState("Disconnected");
  const [errorMsg, setErrorMsg] = useState("");
  const [reconnectSeq, setReconnectSeq] = useState(0);

  const sendResize = useCallback(() => {
    const term = termRef.current;
    const ws = wsRef.current;
    if (!term || !ws || ws.readyState !== 1) {
      return;
    }
    ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
  }, []);

  useEffect(() => {
    if (!open || !connected || !hostRef.current) {
      return;
    }

    let safeUrl: string;
    try {
      safeUrl = assertSafeWsUrl(wsUrl ?? resolveDefaultTerminalWsUrl());
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Invalid terminal WebSocket URL.");
      setStatus("Error");
      return;
    }

    const term = new Terminal({
      convertEol: true,
      fontSize: 12,
      theme: terminalTheme(),
    });
    const fitAddon = new FitAddon();
    term.loadAddon(fitAddon);
    term.open(hostRef.current);
    fitAddon.fit();
    // xterm would send these keys to the shell. The browser's own copy and paste need no clipboard permission.
    term.attachCustomKeyEventHandler((event) => {
      // Selected blank space has no text: it must not empty the clipboard or swallow Ctrl+C.
      const selected = term.getSelection() !== "";
      const action = clipboardKey(event, navigator.platform, selected);
      if (action === "copy") {
        event.preventDefault();
        if (selected) {
          document.execCommand("copy");
          term.clearSelection(); // The next Ctrl+C interrupts again.
        }
      }
      return action === null;
    });
    termRef.current = term;
    onReadTextRef.current?.(() => terminalText(term));
    const stopTheme = onThemeChange(() => {
      term.options.theme = terminalTheme();
    });
    fitRef.current = fitAddon;

    const Factory =
      webSocketFactory ?? (globalThis.WebSocket as unknown as WebSocketConstructor);
    const socket = new Factory(safeUrl);
    wsRef.current = socket;
    setErrorMsg("");
    setStatus("Connecting...");
    let opened = false;
    let exited = false;
    let disposed = false;

    socket.addEventListener("open", () => {
      opened = true;
      retriedRef.current = false;
      setStatus("Connected");
      fitAddon.fit();
      socket.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
    });

    socket.addEventListener("message", (ev) => {
      if (typeof ev.data !== "string") {
        return;
      }
      try {
        const msg = JSON.parse(ev.data) as { type?: string; data?: unknown; code?: unknown };
        if (msg.type === "output" && typeof msg.data === "string") {
          term.write(msg.data);
        } else if (msg.type === "exit") {
          const exitCode = typeof msg.code === "number" ? msg.code : 0;
          exited = true;
          setStatus(`Exited (${exitCode})`);
        }
      } catch {
        // Ignore malformed non-JSON messages
      }
    });

    // A failed socket reports an error, then closes: say what happened once.
    let ended = false;
    const onEnd = (): void => {
      if (ended || disposed || exited) return;
      ended = true;
      const failed = (): void => {
        setStatus("Disconnected");
        setErrorMsg(
          opened
            ? "The terminal lost its connection to Studio."
            : "The terminal could not connect. If Studio was restarted, reload this page.",
        );
      };
      const reauthenticate = reauthRef.current;
      // The bridge refuses a socket whose sign-in expired: sign in again and retry.
      if (!opened && reauthenticate && !retriedRef.current) {
        retriedRef.current = true;
        void reauthenticate().then(
          (result) => {
            if (disposed) return;
            if (result === "ok") setReconnectSeq((n) => n + 1);
            else failed();
          },
          () => {
            if (!disposed) failed();
          },
        );
        return;
      }
      failed();
    };
    socket.addEventListener("error", onEnd);
    socket.addEventListener("close", onEnd);

    const inputSub = term.onData((data) => {
      if (socket.readyState === 1) {
        socket.send(JSON.stringify({ type: "input", data }));
      }
    });

    function onWindowResize(): void {
      fitAddon.fit();
      sendResize();
    }
    window.addEventListener("resize", onWindowResize);
    // The column is resized by dragging, without a window resize.
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(onWindowResize);
    observer?.observe(hostRef.current);

    return () => {
      disposed = true;
      observer?.disconnect();
      stopTheme();
      window.removeEventListener("resize", onWindowResize);
      inputSub.dispose();
      socket.close(1000, "panel closed");
      onReadTextRef.current?.(null);
      term.dispose();
      wsRef.current = null;
      termRef.current = null;
      fitRef.current = null;
    };
  }, [connected, open, reconnectSeq, sendResize, webSocketFactory, wsUrl]);

  if (!open) {
    return null;
  }

  const reconnect = (): void => {
    retriedRef.current = false;
    setReconnectSeq((n) => n + 1);
  };

  return (
    <section className={`terminal-drawer${fill ? " is-fill" : ""}`} aria-label="Integrated Terminal">
      <div className="terminal-bar">
        <div className="terminal-meta">
          <span className="terminal-title">Terminal</span>
          {status === "Connected" ? null : <span className="terminal-status">{status}</span>}
        </div>
        <div className="terminal-actions">
          <button
            type="button"
            className="btn-ghost session-icon-btn"
            aria-label="Clear terminal"
            title="Clear"
            onClick={() => termRef.current?.clear()}
          >
            <Eraser size={14} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="btn-ghost session-icon-btn"
            aria-label="Restart terminal"
            title="Start a new shell"
            disabled={!connected}
            onClick={reconnect}
          >
            <RotateCw size={14} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="btn-ghost session-icon-btn"
            aria-label="Close terminal"
            title="Close"
            onClick={onClose}
          >
            <X size={14} aria-hidden="true" />
          </button>
        </div>
      </div>
      {errorMsg ? (
        <div className="agent-error-banner" role="alert">
          <span>{errorMsg}</span>
          <button type="button" className="btn-secondary" disabled={!connected} onClick={reconnect}>
            Reconnect
          </button>
        </div>
      ) : null}
      <div ref={hostRef} className="terminal-host" data-testid="xterm-container" />
    </section>
  );
}
