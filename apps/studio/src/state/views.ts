import { useReducer } from "react";

/** Which panels, trays and dialogs are open. Nothing here is saved. */
export interface ViewState {
  agent: boolean;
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
  /** The editor column shows the app preview instead of files. */
  previewOpen: boolean;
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
  previewOpen: false,
  apiKeys: { open: false },
};

export function viewsReducer(state: ViewState, action: ViewAction): ViewState {
  switch (action.type) {
    case "set":
      return { ...state, ...action.patch };
    case "toggle":
      return { ...state, [action.view]: !state[action.view] };
    case "toggleTray": {
      const other = action.tray === "verification" ? "processes" : "verification";
      return { ...state, [other]: false, [action.tray]: !state[action.tray] };
    }
    case "showFiles":
      return { ...state, reviewingDiff: false, previewOpen: false };
    case "reset":
      return INITIAL_VIEWS;
  }
}

export type ViewDispatch = (action: ViewAction) => void;

export function useViews(): [ViewState, ViewDispatch] {
  return useReducer(viewsReducer, INITIAL_VIEWS);
}
