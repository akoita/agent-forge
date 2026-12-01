import { ExternalLink, RotateCw, X } from "lucide-react";
import { useEffect, useState } from "react";
import type { PreviewPort } from "../types/workspace";

/** Viewport widths the preview can emulate; `null` fills the pane. */
export const DEVICE_WIDTHS: ReadonlyArray<{ id: string; label: string; width: number | null }> = [
  { id: "fit", label: "Fit", width: null },
  { id: "desktop", label: "Desktop", width: 1280 },
  { id: "tablet", label: "Tablet", width: 768 },
  { id: "phone", label: "Phone", width: 390 },
];

export interface PreviewTarget {
  sessionId: string;
  port: number;
  /** Loopback origin of the forwarded port, ending with "/". */
  url: string;
}

interface PreviewPaneProps {
  target: PreviewTarget;
  ports: PreviewPort[];
  onSelectPort: (port: PreviewPort) => void;
  onClose: () => void;
}

function normalizePath(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) {
    return "/";
  }
  return trimmed.startsWith("/") ? trimmed : `/${trimmed}`;
}

/**
 * Shows a server the agent started in its sandbox, inside Studio.
 *
 * The page loads from its own loopback origin, so it cannot read Studio's
 * session; the frame's own navigation is cross-origin and therefore not
 * observable, so the path box shows what the user asked for.
 */
export function PreviewPane({ target, ports, onSelectPort, onClose }: PreviewPaneProps) {
  const [path, setPath] = useState("/");
  const [draftPath, setDraftPath] = useState("/");
  const [deviceId, setDeviceId] = useState("fit");
  const [reloadKey, setReloadKey] = useState(0);

  // A different server starts at its root.
  useEffect(() => {
    setPath("/");
    setDraftPath("/");
  }, [target.url]);

  const base = target.url.replace(/\/+$/, "");
  const src = `${base}${path}`;
  const device = DEVICE_WIDTHS.find((d) => d.id === deviceId) ?? DEVICE_WIDTHS[0];

  const navigate = (): void => {
    const next = normalizePath(draftPath);
    setDraftPath(next);
    if (next === path) {
      setReloadKey((k) => k + 1);
    } else {
      setPath(next);
    }
  };

  return (
    <section className="preview-pane" aria-label="Preview">
      <div className="preview-toolbar">
        {ports.length > 1 ? (
          <select
            className="preview-port-select"
            aria-label="Server"
            value={`${target.sessionId}:${target.port}`}
            onChange={(event) => {
              const next = ports.find((p) => `${p.sessionId}:${p.port}` === event.target.value);
              if (next) {
                onSelectPort(next);
              }
            }}
          >
            {ports.map((p) => (
              <option key={`${p.sessionId}:${p.port}`} value={`${p.sessionId}:${p.port}`}>
                Port {p.port}
              </option>
            ))}
          </select>
        ) : (
          <span className="preview-port-label">Port {target.port}</span>
        )}
        <button
          type="button"
          className="preview-icon-btn"
          aria-label="Reload preview"
          title="Reload"
          onClick={() => setReloadKey((k) => k + 1)}
        >
          <RotateCw size={14} strokeWidth={2} aria-hidden="true" />
        </button>
        <form
          className="preview-url"
          onSubmit={(event) => {
            event.preventDefault();
            navigate();
          }}
        >
          <span className="preview-origin" aria-hidden="true">
            {base}
          </span>
          <input
            aria-label="Preview path"
            value={draftPath}
            spellCheck={false}
            onChange={(event) => setDraftPath(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                setDraftPath(path);
              }
            }}
          />
        </form>
        <div className="preview-devices" role="group" aria-label="Viewport width">
          {DEVICE_WIDTHS.map((d) => (
            <button
              key={d.id}
              type="button"
              className={`preview-device${d.id === deviceId ? " active" : ""}`}
              aria-pressed={d.id === deviceId}
              title={d.width ? `${d.label} (${d.width}px)` : "Fill the pane"}
              onClick={() => setDeviceId(d.id)}
            >
              {d.label}
            </button>
          ))}
        </div>
        <a
          className="preview-icon-btn"
          href={src}
          target="_blank"
          rel="noopener noreferrer"
          aria-label="Open in a browser tab"
          title="Open in a browser tab"
        >
          <ExternalLink size={14} strokeWidth={2} aria-hidden="true" />
        </a>
        <button
          type="button"
          className="preview-icon-btn"
          aria-label="Close preview"
          title="Close preview"
          onClick={onClose}
        >
          <X size={14} strokeWidth={2} aria-hidden="true" />
        </button>
      </div>
      <div className="preview-stage">
        <iframe
          key={`${src}#${reloadKey}`}
          className="preview-frame"
          title={`Preview of port ${target.port}`}
          src={src}
          sandbox="allow-scripts allow-same-origin allow-forms allow-popups allow-modals allow-downloads"
          style={device.width ? { width: `${device.width}px` } : undefined}
        />
      </div>
    </section>
  );
}
