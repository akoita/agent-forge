import { X } from "lucide-react";
import type { MarkdownViewMode, OpenTab } from "../types/workspace";

const VIEW_MODES: { mode: MarkdownViewMode; label: string; hint: string }[] = [
  { mode: "edit", label: "Edit", hint: "Edit the Markdown source" },
  { mode: "split", label: "Split", hint: "Source beside a live preview" },
  { mode: "preview", label: "Preview", hint: "Rendered preview (Ctrl+Shift+V)" },
];

interface TabBarProps {
  tabs: OpenTab[];
  activePath: string | null;
  saving: boolean;
  onSelectTab: (path: string) => void;
  onCloseTab: (path: string) => void;
  onSaveActive: () => void;
  onRevertActive: () => void;
  /** Set for a Markdown tab: the current view and how to change it. */
  markdownView?: MarkdownViewMode;
  onMarkdownViewChange?: (mode: MarkdownViewMode) => void;
}

export function TabBar({
  tabs,
  activePath,
  saving,
  onSelectTab,
  onCloseTab,
  onSaveActive,
  onRevertActive,
  markdownView,
  onMarkdownViewChange,
}: TabBarProps) {
  const activeTab = tabs.find((tab) => tab.path === activePath) ?? null;

  return (
    <div className="studio-tabbar">
      <div className="tab-strip" role="tablist" aria-label="Open files">
        {tabs.map((tab) => {
          const isActive = tab.path === activePath;
          const label = tab.path.split("/").pop() ?? tab.path;
          return (
            <div
              key={tab.path}
              className={`tab-item${isActive ? " is-active" : ""}`}
              role="tab"
              aria-selected={isActive}
            >
              <button
                type="button"
                className="tab-select"
                onClick={() => onSelectTab(tab.path)}
                title={tab.path}
              >
                <span>{label}</span>
                {tab.dirty ? (
                  <span className="dirty-dot" aria-label="Unsaved changes">
                    ●
                  </span>
                ) : null}
              </button>
              <button
                type="button"
                className="tab-close"
                onClick={() => onCloseTab(tab.path)}
                aria-label={`Close ${label}`}
              >
                <X size={12} strokeWidth={2} aria-hidden="true" />
              </button>
            </div>
          );
        })}
      </div>

      {activeTab ? (
        <div className="tab-actions">
          {markdownView && onMarkdownViewChange ? (
            <div className="view-toggle" role="group" aria-label="Markdown view">
              {VIEW_MODES.map(({ mode, label, hint }) => (
                <button
                  key={mode}
                  type="button"
                  className={markdownView === mode ? "is-active" : undefined}
                  aria-pressed={markdownView === mode}
                  title={hint}
                  onClick={() => onMarkdownViewChange(mode)}
                >
                  {label}
                </button>
              ))}
            </div>
          ) : null}
          {activeTab.dirty || saving ? (
            <>
              <button
                type="button"
                className="btn-secondary"
                disabled={!activeTab.dirty || saving}
                onClick={onRevertActive}
              >
                Revert
              </button>
              <button
                type="button"
                className="btn-primary"
                disabled={!activeTab.dirty || saving}
                onClick={onSaveActive}
              >
                {saving ? "Saving..." : "Save"}
              </button>
            </>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
