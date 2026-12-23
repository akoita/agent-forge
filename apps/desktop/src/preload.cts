/** What Studio's page can reach of the app: updates and quitting, and nothing else (ADR-062). */
import { contextBridge, ipcRenderer, type IpcRendererEvent } from "electron";

contextBridge.exposeInMainWorld("agentForgeDesktop", {
  quit: (unsaved: boolean) => ipcRenderer.invoke("app:quit", unsaved),
  updates: {
    /** The state now, or null when this app cannot update itself. */
    state: () => ipcRenderer.invoke("updates:state"),
    onState: (listener: (state: unknown) => void) => {
      const forward = (_event: IpcRendererEvent, state: unknown): void => listener(state);
      ipcRenderer.on("updates:state", forward);
      return () => void ipcRenderer.off("updates:state", forward);
    },
    check: () => ipcRenderer.invoke("updates:check"),
    update: () => ipcRenderer.invoke("updates:update"),
    cancel: () => ipcRenderer.invoke("updates:cancel"),
    setAutomatic: (on: boolean) => ipcRenderer.invoke("updates:automatic", on),
    setUnsaved: (unsaved: boolean) => ipcRenderer.invoke("updates:unsaved", unsaved),
  },
});
