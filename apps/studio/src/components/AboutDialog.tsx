import { Info } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useDesktopUpdate } from "../state/desktopUpdates";
import { LINKS } from "../utils/links";
import { CopyButton } from "./CopyButton";
import { DialogHeader } from "./DialogHeader";

/** The version of the Agent Forge that serves this page; null while asking, "" when it does not answer. */
function useServerVersion(): string | null {
  const [version, setVersion] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    const ask = async (): Promise<string> => {
      const resp = await fetch("/healthz", { cache: "no-store", credentials: "same-origin" });
      const body = (await resp.json()) as { version?: unknown };
      return typeof body.version === "string" ? body.version : "";
    };
    void ask()
      .catch(() => "")
      .then((found) => {
        if (!cancelled) setVersion(found);
      });
    return () => {
      cancelled = true;
    };
  }, []);
  return version;
}

/** Which version runs, and what to paste into a bug report. */
export function AboutDialog({ onClose }: { onClose: () => void }) {
  const cardRef = useRef<HTMLElement>(null);
  const server = useServerVersion();
  const app = useDesktopUpdate()?.state.current;

  useEffect(() => {
    cardRef.current?.focus();
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const rows = [
    { name: "Agent Forge", value: server === null ? "…" : server || "No answer" },
    ...(app ? [{ name: "Desktop app", value: app }] : []),
  ];
  const details = [...rows.map(({ name, value }) => `${name}: ${value}`), `Browser: ${navigator.userAgent}`].join("\n");
  const link = (href: string, text: string) => (
    <a href={href} target="_blank" rel="noreferrer">
      {text}
    </a>
  );

  return (
    <div className="dialog-backdrop" role="presentation" onClick={onClose}>
      <section
        ref={cardRef}
        className="dialog about-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="about-title"
        tabIndex={-1}
        onClick={(event) => event.stopPropagation()}
      >
        <DialogHeader titleId="about-title" title="About Agent Forge Studio" icon={Info} onClose={onClose} />
        <div className="dialog-body">
          <dl className="about-versions">
            {rows.map(({ name, value }) => (
              <div key={name}>
                <dt>{name}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
          <p className="about-links">
            {link(LINKS.project, "Project page")}
            {link(LINKS.releases, "Release notes")}
            {link(LINKS.license, "MIT License")}
          </p>
          <p className="about-credit">Designed with help from {link(LINKS.stitch, "Stitch")}, a Google Labs project.</p>
        </div>
        <footer className="dialog-footer">
          <span className="about-hint">Reporting a problem? Include these details.</span>
          <CopyButton text={details} label="Copy version details" className="btn-secondary">
            Copy details
          </CopyButton>
        </footer>
      </section>
    </div>
  );
}
