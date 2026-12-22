import { existsSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { app, BrowserWindow, dialog, Menu, session, shell, type MenuItemConstructorOptions, type Session } from "electron";
import { StudioBridge, type StudioAddress } from "./bridge.js";
import { commandFromSettings, defaultCommand, type LaunchCommand } from "./command.js";
import { isWebLink, linkLimiter, mayUsePermission, originOf } from "./policy.js";

const settingsPath = (): string => path.join(app.getPath("userData"), "desktop.json");
const startingPage = path.join(import.meta.dirname, "..", "static", "starting.html");

let address: StudioAddress | null = null;
let quitting = false;
const mayOpenLink = linkLimiter();
const bridge = new StudioBridge((log) => void recover("Studio stopped.", log));

function launchCommand(): LaunchCommand {
  const custom = existsSync(settingsPath()) ? commandFromSettings(readFileSync(settingsPath(), "utf8")) : null;
  return custom ?? defaultCommand(process.platform, process.env);
}

/** In memory only: the sign-in cookie ends with the app and never reaches the disk. */
function studioSession(): Session {
  const ses = session.fromPartition("studio");
  ses.setPermissionRequestHandler((_contents, permission, callback, details) =>
    callback(address !== null && mayUsePermission(permission, details.requestingUrl, address.origin)),
  );
  ses.setPermissionCheckHandler(
    (_contents, permission, origin) => address !== null && mayUsePermission(permission, origin, address.origin),
  );
  return ses;
}

function openWindow(): BrowserWindow {
  const window = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 720,
    minHeight: 480,
    title: "Agent Forge Studio",
    webPreferences: { session: studioSession(), contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  const { webContents } = window;
  webContents.setWindowOpenHandler(({ url }) => {
    if (isWebLink(url) && mayOpenLink()) void shell.openExternal(url);
    return { action: "deny" };
  });
  webContents.on("will-navigate", (event) => {
    if (originOf(event.url) !== address?.origin) event.preventDefault();
  });
  webContents.on("will-attach-webview", (event) => event.preventDefault());
  void show(window);
  return window;
}

/** Load Studio with its token, so a reload signs in again however old the session is. */
async function show(window: BrowserWindow): Promise<void> {
  try {
    if (!address) await window.loadFile(startingPage);
    else {
      // Only the fragment may differ from the current URL, which would not reload.
      if (originOf(window.webContents.getURL()) === address.origin) await window.loadFile(startingPage);
      await window.loadURL(address.connectUrl);
    }
  } catch {
    // A newer load replaced this one, or the window closed.
  }
}

async function startStudio(): Promise<void> {
  try {
    const started = await bridge.start(launchCommand(), app.getPath("home"));
    address = started;
    for (const window of BrowserWindow.getAllWindows()) void show(window);
  } catch (error) {
    if (!quitting) await recover("Studio could not start.", (error as Error).message);
  }
}

async function recover(title: string, detail: string): Promise<void> {
  if (quitting) return;
  address = null;
  for (const window of BrowserWindow.getAllWindows()) void show(window);
  const { response } = await dialog.showMessageBox({
    type: "error",
    title: "Agent Forge Studio",
    message: title,
    detail: `${detail.slice(-1_500)}\n\nInstall Agent Forge first, or set the command that starts it in the settings file.`,
    buttons: ["Try Again", "Open Settings File", "Quit"],
    defaultId: 0,
    cancelId: 2,
  });
  if (response === 2) return app.quit();
  if (response === 1) {
    openSettings();
    return recover(title, detail);
  }
  return startStudio();
}

function openSettings(): void {
  if (!existsSync(settingsPath())) {
    const { file, args } = defaultCommand(process.platform, process.env);
    writeFileSync(settingsPath(), `${JSON.stringify({ command: [file, ...args] }, null, 2)}\n`);
  }
  void shell.openPath(settingsPath());
}

function buildMenu(): Menu {
  const template: MenuItemConstructorOptions[] = [
    ...(process.platform === "darwin" ? [{ role: "appMenu" } as const] : []),
    {
      label: "File",
      submenu: [
        { label: "New Window", accelerator: "CmdOrCtrl+Shift+N", click: () => void openWindow() },
        { label: "Open Settings File", click: openSettings },
        { type: "separator" },
        process.platform === "darwin" ? { role: "close" } : { role: "quit" },
      ],
    },
    { role: "editMenu" },
    {
      label: "View",
      submenu: [
        {
          label: "Reload",
          click: () => {
            const window = BrowserWindow.getFocusedWindow();
            if (window) void show(window);
          },
        },
        { role: "toggleDevTools" },
        { type: "separator" },
        { role: "resetZoom" },
        { role: "zoomIn" },
        { role: "zoomOut" },
        { type: "separator" },
        { role: "togglefullscreen" },
      ],
    },
    { role: "windowMenu" },
  ];
  return Menu.buildFromTemplate(template);
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => void openWindow());
  app.on("activate", () => {
    if (app.isReady() && BrowserWindow.getAllWindows().length === 0) openWindow();
  });
  app.on("window-all-closed", () => {
    if (process.platform !== "darwin") app.quit();
  });
  app.on("before-quit", (event) => {
    if (quitting) return;
    quitting = true;
    event.preventDefault();
    void bridge.stop().finally(() => app.quit());
  });
  void app.whenReady().then(() => {
    Menu.setApplicationMenu(buildMenu());
    openWindow();
    void startStudio();
  });
}
