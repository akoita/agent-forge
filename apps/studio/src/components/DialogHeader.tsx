import { X, type LucideIcon } from "lucide-react";

interface DialogHeaderProps {
  /** Id of the title, for the dialog's `aria-labelledby`. */
  titleId: string;
  title: string;
  icon: LucideIcon;
  /** Closes the dialog. Omit when the dialog cannot be dismissed. */
  onClose?: () => void;
  /** Accessible name of the close button. */
  closeLabel?: string;
}

/**
 * The header every Studio dialog shares: an icon and title on the left, and
 * the Esc hint with a close button on the right.
 */
export function DialogHeader({ titleId, title, icon: Icon, onClose, closeLabel = "Close" }: DialogHeaderProps) {
  return (
    <header className="dialog-header">
      <div className="dialog-title">
        <Icon size={16} aria-hidden="true" className="dialog-title-icon" />
        <h2 id={titleId}>{title}</h2>
      </div>
      {onClose ? (
        <div className="dialog-header-actions">
          <span className="dialog-esc-hint">
            <kbd>Esc</kbd> to close
          </span>
          <button type="button" className="dialog-close" aria-label={closeLabel} onClick={onClose}>
            <X size={16} aria-hidden="true" />
          </button>
        </div>
      ) : null}
    </header>
  );
}
