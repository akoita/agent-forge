import { useEffect, useMemo, useRef, useState } from "react";
import type { WorkspaceTransport } from "../types/workspace";

/**
 * The client a view works through. A project's view keeps its own. Without a
 * project each conversation has a folder of its own (ADR-061), so the view
 * works in the folder of the conversation on screen.
 */
export function useFolderClient(project: WorkspaceTransport) {
  const [folder, setFolder] = useState("");
  const client = useMemo(() => (folder && project.forFolder ? project.forFolder(folder) : project), [folder, project]);
  return { client, folder, setFolder };
}

interface FollowConversationDeps {
  /** This view holds the conversations that belong to no project. */
  scratch: boolean;
  /** Folder of the conversation on screen, or "" until it has loaded. */
  activeFolder: string;
  /** Folder the view works in now. */
  folder: string;
  /** Leave `folder` for the conversation's: keep unsaved edits, forget what was shown. */
  enter: (next: string) => void;
  /** Load the files, memory and threads of the folder just entered. */
  load: () => void;
}

/** Move a view without a project to the folder of whichever conversation is on screen. */
export function useFollowConversation({ scratch, activeFolder, folder, enter, load }: FollowConversationDeps): void {
  const latest = useRef({ enter, load });
  latest.current = { enter, load };
  useEffect(() => {
    if (scratch && activeFolder && activeFolder !== folder) latest.current.enter(activeFolder);
  }, [activeFolder, folder, scratch]);
  useEffect(() => {
    if (scratch && folder) latest.current.load();
  }, [folder, scratch]);
}
