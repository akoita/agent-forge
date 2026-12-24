import { GitPullRequest } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import type { PullRequestText } from "../types/workspace";
import { DialogHeader } from "./DialogHeader";

interface PullRequestDialogProps {
  text: PullRequestText;
  busy: boolean;
  onOpen: (text: PullRequestText) => void;
  onClose: () => void;
}

/** What a thread's pull request will say, to read and change before it is posted. */
export function PullRequestDialog({ text, busy, onOpen, onClose }: PullRequestDialogProps) {
  const [title, setTitle] = useState(text.title);
  const [body, setBody] = useState(text.body);
  const cardRef = useRef<HTMLFormElement>(null);

  useEffect(() => {
    cardRef.current?.focus();
  }, []);
  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const submit = (event: FormEvent): void => {
    event.preventDefault();
    onOpen({ title: title.trim(), body });
  };

  return (
    // A click beside the dialog does not close it: that would lose what was written.
    <div className="dialog-backdrop" role="presentation">
      <form
        ref={cardRef}
        className="dialog pull-request-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="pull-request-title"
        tabIndex={-1}
        onSubmit={submit}
      >
        <DialogHeader titleId="pull-request-title" title="Open a pull request" icon={GitPullRequest} onClose={onClose} />
        <div className="dialog-body">
          <label>
            <span>Title</span>
            <input value={title} maxLength={250} onChange={(event) => setTitle(event.target.value)} />
          </label>
          <label>
            <span>Description</span>
            <textarea value={body} rows={16} maxLength={60000} onChange={(event) => setBody(event.target.value)} />
          </label>
        </div>
        <footer className="dialog-footer">
          <span className="about-hint">Everyone who can see the repository can read this.</span>
          <button type="submit" className="super-btn super-btn-primary" disabled={busy || !title.trim()}>
            <GitPullRequest size={14} aria-hidden="true" /> Open pull request
          </button>
        </footer>
      </form>
    </div>
  );
}
