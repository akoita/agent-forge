import { useReducer } from "react";

/** Which panels, trays and dialogs are open. Nothing here is saved. */
export interface ViewState {
  agent: boolean;
  /** The session sidebar beside the chat. */
  sessions: boolean;
  memory: boolean;
  superAgent: boolean;
  terminal: boolean;
  verification: boolean;
  processes: boolean;
  palette: boolean;
  shortcuts: boolean;
  quickOpen: boolean;
  folderPicker: boolean;
  /** The editor column shows the diff review instead of files. */
  reviewingDiff: boolean;
  activeDiffId: string | null;
  /** The editor column shows the hunks to review (ADR-034). */
  changes: boolean;
  /** File whose hunks the changes view scrolls to. */
  changesFocus: string | null;
  /** The editor column shows the app preview instead of files. */
  previewOpen: boolean;
  /** The editor column compares the open session with this one (#345). */
  compareWith: string | null;
  apiKeys: { open: boolean; provider?: string };
}

export type ToggleView = {
  [K in keyof ViewState]: ViewState[K] extends boolean ? K : never;
}[keyof ViewState];

export type ViewAction =
  | { type: "set"; patch: Partial<ViewState> }
  | { type: "toggle"; view: ToggleView }
  /** Open one bottom tray and close the other, or close it if it is open. */
  | { type: "toggleTray"; tray: "verification" | "processes" }
  /** Show files again in the editor column. */
  | { type: "showFiles" }
  | { type: "reset" };

export const INITIAL_VIEWS: ViewState = {
  agent: false,
  sessions: false,
  memory: false,
  superAgent: false,
  terminal: false,
  verification: false,
  processes: false,
  palette: false,
  shortcuts: false,
  quickOpen: false,
  folderPicker: false,
  reviewingDiff: false,
  activeDiffId: null,
  changes: false,
  changesFocus: null,
  previewOpen: false,
  compareWith: null,
  apiKeys: { open: false },
};

/**
 * The Agent and the Super-Agent share one chat slot: opening one closes the
 * other, and closing the Super-Agent goes back to the Agent.
 */
function oneChat(next: ViewState, changed: Partial<ViewState>): ViewState {
  if (changed.agent === true && changed.superAgent === undefined) return { ...next, superAgent: false };
  if (changed.superAgent !== undefined && changed.agent === undefined) return { ...next, agent: !changed.superAgent };
  return next;
}

export function viewsReducer(state: ViewState, action: ViewAction): ViewState {
  switch (action.type) {
    case "set":
      return oneChat({ ...state, ...action.patch }, action.patch);
    case "toggle": {
      const value = !state[action.view];
      return oneChat({ ...state, [action.view]: value }, { [action.view]: value });
    }
    case "toggleTray": {
      const other = action.tray === "verification" ? "processes" : "verification";
      return { ...state, [other]: false, [action.tray]: !state[action.tray] };
    }
    case "showFiles":
      return { ...state, reviewingDiff: false, previewOpen: false, changes: false, compareWith: null };
    case "reset":
      return INITIAL_VIEWS;
  }
}

export type ViewDispatch = (action: ViewAction) => void;

export function useViews(): [ViewState, ViewDispatch] {
  return useReducer(viewsReducer, INITIAL_VIEWS);
}
