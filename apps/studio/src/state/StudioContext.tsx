import { createContext, useContext, type ReactNode } from "react";
import type { EditorRenderer } from "../components/CodeEditorPane";
import type { DiffRenderer } from "../components/DiffReviewPane";
import type { WebSocketConstructor } from "../services/acpClient";
import type { StudioAction } from "../utils/actions";
import type { StudioStore } from "./useStudioStore";

/** Test seams: renderers that stand in for Monaco and xterm. */
export interface StudioRenderers {
  editorRenderer?: EditorRenderer;
  diffRenderer?: DiffRenderer;
  terminalWsFactory?: WebSocketConstructor;
}

export interface StudioContextValue {
  store: StudioStore;
  actions: StudioAction[];
  renderers: StudioRenderers;
}

const StudioContext = createContext<StudioContextValue | null>(null);

export function StudioProvider({ value, children }: { value: StudioContextValue; children: ReactNode }) {
  return <StudioContext.Provider value={value}>{children}</StudioContext.Provider>;
}

/** The Studio store, actions and renderers, for components inside `StudioApp`. */
export function useStudio(): StudioContextValue {
  const value = useContext(StudioContext);
  if (!value) {
    throw new Error("useStudio must be used inside StudioProvider");
  }
  return value;
}
