import { ChevronDown, ChevronRight, File, FileText, Folder, FolderOpen, Settings2, type LucideIcon } from "lucide-react";
import { useMemo, useState } from "react";
import type { GitStatusEntry, TreeEntry } from "../types/workspace";
import { buildFileTree, formatGitBadge, type FileTreeNode } from "../utils/fuzzy";

interface FileExplorerProps {
  /** Width in px; the sidebar's CSS width applies when absent. */
  width?: number;
  /** Kept mounted while another side panel is open, so opened folders stay open. */
  hidden?: boolean;
  entries: TreeEntry[];
  activePath: string | null;
  dirtyPaths: ReadonlySet<string>;
  gitStatusMap: ReadonlyMap<string, GitStatusEntry>;
  onSelectFile: (path: string) => void;
}

interface TreeBranchProps {
  node: FileTreeNode;
  depth: number;
  activePath: string | null;
  dirtyPaths: ReadonlySet<string>;
  gitStatusMap: ReadonlyMap<string, GitStatusEntry>;
  isOpen: (path: string) => boolean;
  onToggleDir: (path: string) => void;
  onSelectFile: (path: string) => void;
}

const CONFIG_FILE = /\.(toml|json|ya?ml|ini|cfg|lock|env)$|^\.|^(Makefile|Dockerfile)$/i;
const TEXT_FILE = /\.(md|mdx|txt|rst)$/i;

/** True when *dirPath* is a folder that contains *filePath*. */
export function containsPath(dirPath: string, filePath: string | null): boolean {
  return filePath !== null && filePath.startsWith(`${dirPath}/`);
}

/** A file's icon by kind: prose, configuration, or anything else. */
function fileIcon(name: string): LucideIcon {
  if (TEXT_FILE.test(name)) return FileText;
  if (CONFIG_FILE.test(name)) return Settings2;
  return File;
}

function TreeBranch({
  node,
  depth,
  activePath,
  dirtyPaths,
  gitStatusMap,
  isOpen,
  onToggleDir,
  onSelectFile,
}: TreeBranchProps) {
  const { entry, children } = node;
  const paddingLeft = 8 + depth * 14;

  if (entry.kind === "directory") {
    const isCollapsed = !isOpen(entry.path);
    return (
      <div className="tree-branch">
        <button
          type="button"
          className="tree-item tree-dir"
          style={{ paddingLeft }}
          onClick={() => onToggleDir(entry.path)}
          aria-expanded={!isCollapsed}
        >
          <span className="tree-chevron" aria-hidden="true">
            {isCollapsed ? <ChevronRight size={14} /> : <ChevronDown size={14} />}
          </span>
          {isCollapsed ? (
            <Folder className="tree-icon" size={14} aria-hidden="true" />
          ) : (
            <FolderOpen className="tree-icon" size={14} aria-hidden="true" />
          )}
          <span className="tree-name">{entry.name}</span>
        </button>
        {!isCollapsed
          ? children.map((child) => (
              <TreeBranch
                key={child.entry.path}
                node={child}
                depth={depth + 1}
                activePath={activePath}
                dirtyPaths={dirtyPaths}
                gitStatusMap={gitStatusMap}
                isOpen={isOpen}
                onToggleDir={onToggleDir}
                onSelectFile={onSelectFile}
              />
            ))
          : null}
      </div>
    );
  }

  const badge = formatGitBadge(gitStatusMap.get(entry.path));
  const isActive = activePath === entry.path;
  const isDirty = dirtyPaths.has(entry.path);
  const Icon = fileIcon(entry.name);

  return (
    <button
      type="button"
      className={`tree-item tree-file${isActive ? " is-active" : ""}`}
      style={{ paddingLeft }}
      onClick={() => onSelectFile(entry.path)}
      title={entry.path}
    >
      <span className="tree-label">
        <Icon className="tree-icon" size={14} aria-hidden="true" />
        <span className="tree-name">{entry.name}</span>
      </span>
      <span className="tree-badges">
        {isDirty ? (
          <span className="dirty-dot" aria-label="Unsaved changes">
            ●
          </span>
        ) : null}
        {badge ? <span className={`git-badge git-badge-${badge.toLowerCase()}`}>{badge}</span> : null}
      </span>
    </button>
  );
}

export function FileExplorer({
  entries,
  activePath,
  dirtyPaths,
  gitStatusMap,
  onSelectFile,
  width,
  hidden = false,
}: FileExplorerProps) {
  // Folders start closed, so a large project (build output, dependencies)
  // loads as a short list. The open file's folders open by themselves until
  // the user toggles them.
  const [toggled, setToggled] = useState<ReadonlyMap<string, boolean>>(() => new Map());
  const tree = useMemo(() => buildFileTree(entries), [entries]);

  function isOpen(dirPath: string): boolean {
    return toggled.get(dirPath) ?? containsPath(dirPath, activePath);
  }

  function handleToggleDir(dirPath: string): void {
    const open = isOpen(dirPath);
    setToggled((prev) => new Map(prev).set(dirPath, !open));
  }

  return (
    <aside
      className="studio-sidebar"
      hidden={hidden}
      aria-label="Workspace Explorer"
      style={width ? { width: `${width}px` } : undefined}
    >
      <div className="panel-header">Files</div>
      <div className="tree-container" role="tree">
        {tree.length === 0 ? (
          <div className="empty-hint">This folder has no files yet. Files you or the agent add show up here.</div>
        ) : (
          tree.map((node) => (
            <TreeBranch
              key={node.entry.path}
              node={node}
              depth={0}
              activePath={activePath}
              dirtyPaths={dirtyPaths}
              gitStatusMap={gitStatusMap}
              isOpen={isOpen}
              onToggleDir={handleToggleDir}
              onSelectFile={onSelectFile}
            />
          ))
        )}
      </div>
    </aside>
  );
}
