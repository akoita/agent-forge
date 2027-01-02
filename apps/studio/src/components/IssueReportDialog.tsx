import { ExternalLink, MessageSquareReply } from "lucide-react";
import { useEffect, useRef } from "react";
import type { IssueReport } from "../types/workspace";
import { DialogHeader } from "./DialogHeader";
import { SafeMarkdown } from "./SafeMarkdown";

interface IssueReportDialogProps {
  report: IssueReport;
  busy: boolean;
  onPost: () => void;
  onClose: () => void;
}

/** The comment as it will read on the issue. Nothing is sent before you post it. */
export function IssueReportDialog({ report, busy, onPost, onClose }: IssueReportDialogProps) {
  const cardRef = useRef<HTMLDivElement>(null);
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
  return (
    <div className="dialog-backdrop" role="presentation" onClick={onClose}>
      <div
        ref={cardRef}
        className="dialog pull-request-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="issue-report-title"
        tabIndex={-1}
        onClick={(event) => event.stopPropagation()}
      >
        <DialogHeader
          titleId="issue-report-title"
          title={`${report.updates ? "Update the comment" : "Comment"} on issue #${report.number}`}
          icon={MessageSquareReply}
          onClose={onClose}
        />
        <div className="dialog-body issue-report-body">
          <SafeMarkdown text={report.body} />
        </div>
        <footer className="dialog-footer">
          <a className="about-hint" href={report.url} target="_blank" rel="noopener noreferrer">
            {report.repo} #{report.number} <ExternalLink size={12} aria-hidden="true" />
          </a>
          <button type="button" className="super-btn super-btn-primary" disabled={busy} onClick={onPost}>
            <MessageSquareReply size={14} aria-hidden="true" /> {report.updates ? "Update on GitHub" : "Post on GitHub"}
          </button>
        </footer>
      </div>
    </div>
  );
}
