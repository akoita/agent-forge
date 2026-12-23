import { ArrowDownToLine } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { UpdateState } from "../state/desktopUpdates";
import { DialogHeader } from "./DialogHeader";

/** A normal install ends well before this, so after it the user gets the page back. */
export const SLOW_INSTALL_MS = 90_000;

/** What happens next, which differs by system; see `install` in `apps/desktop/src/main.ts`. */
function nextStep(): string {
  const agent = navigator.userAgent;
  if (/Macintosh/.test(agent)) return "Studio closes and its installer opens. Drag Agent Forge Studio to Applications, then open it.";
  if (/Linux/.test(agent)) return "Your system may ask for your password. Studio then closes and opens again by itself.";
  return "Studio closes and opens again by itself. This usually takes less than a minute.";
}

/**
 * Covers Studio while the desktop app installs an update. The app stops the
 * bridge on purpose then, so the page's connection errors would only alarm.
 * They show again when the user goes back to Studio, or when the install fails.
 */
export function InstallingUpdate({ update, onDismiss }: { update: UpdateState; onDismiss: () => void }) {
  const cardRef = useRef<HTMLElement>(null);
  const [slow, setSlow] = useState(false);

  useEffect(() => {
    cardRef.current?.focus();
    const timer = window.setTimeout(() => setSlow(true), SLOW_INSTALL_MS);
    return () => window.clearTimeout(timer);
  }, []);

  return (
    <div className="dialog-backdrop is-installing" role="presentation">
      <section
        ref={cardRef}
        className="dialog installing-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="installing-title"
        tabIndex={-1}
      >
        <DialogHeader titleId="installing-title" title={`Updating to ${update.version}`} icon={ArrowDownToLine} />
        <div className="dialog-body" role="status">
          <p className="installing-text">{nextStep()}</p>
          {slow ? (
            <p className="dialog-hint">
              This is taking longer than usual. You can keep waiting, or go back to Studio to see its state.
              {update.notesUrl ? " If Studio does not open again, install the new version by hand." : null}
            </p>
          ) : null}
        </div>
        {slow ? (
          <footer className="dialog-footer">
            {update.notesUrl ? (
              <a href={update.notesUrl} target="_blank" rel="noreferrer">
                Open download page
              </a>
            ) : (
              <span />
            )}
            <button type="button" className="btn-secondary" onClick={onDismiss}>
              Back to Studio
            </button>
          </footer>
        ) : null}
      </section>
    </div>
  );
}
