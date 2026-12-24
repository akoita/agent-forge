import { FolderOpen } from "lucide-react";
import type { ProjectEntry } from "../types/workspace";

interface OpenProjectProps {
  /** Folders used before, newest first. */
  recent: ProjectEntry[];
  onOpenFolder: () => void;
  onOpenRecent: (root: string) => void;
}

const MAX_RECENT = 3;

/** In an empty conversation without a project: the way to work in one instead. */
export function OpenProject({ recent, onOpenFolder, onOpenRecent }: OpenProjectProps) {
  return (
    <div className="open-project" role="group" aria-label="Work in a project">
      <span>Or work in a project:</span>
      {recent.slice(0, MAX_RECENT).map((project) => (
        <button
          key={project.root}
          type="button"
          className="btn-secondary open-project-recent"
          title={project.root}
          onClick={() => onOpenRecent(project.root)}
        >
          {project.name}
        </button>
      ))}
      <button type="button" className="btn-secondary btn-with-icon" onClick={onOpenFolder}>
        <FolderOpen size={14} aria-hidden="true" />
        Open folder
      </button>
    </div>
  );
}
