import { existsSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { app, BrowserWindow, dialog, Menu, session, shell, type MenuItemConstructorOptions, type Session } from "electron";
import { StudioBridge, type StudioAddress } from "./bridge.js";
import { commandFromSettings, defaultCommand, SETTINGS_TEMPLATE, type LaunchCommand } from "./command.js";
import { isWebLink, linkLimiter, mayUsePermission, originOf } from "./policy.js";
import { shippedRuntime } from "./runtime.js";
import { altTap, overlayColors } from "./titlebar.js";

/** Studio's top bar without its bottom line. */
const BAR_HEIGHT = 39;
const mergedBar = process.platform !== "darwin";

const settingsPath = (): string => path.join(app.getPath("userData"), "desktop.json");
const startingPage = path.join(import.meta.dirname, "..", "static", "starting.html");

let address: StudioAddress | null = null;
let quitting = false;
const mayOpenLink = linkLimiter();
const bridge = new StudioBridge((log) => void recover("Studio stopped.", log));

const runtime = app.isPackaged ? shippedRuntime(process.resourcesPath, process.platform, process.env) : null;

async function launchCommand(): Promise<LaunchCommand> {
  const custom = existsSync(settingsPath()) ? commandFromSettings(readFileSync(settingsPath(), "utf8")) : null;
  return custom ?? (await runtime?.prepare()) ?? defaultCommand(process.platform, process.env);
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
    // Studio's top bar is the title bar. macOS keeps its own.
    ...(mergedBar ? { titleBarStyle: "hidden" as const, titleBarOverlay: { height: BAR_HEIGHT } } : {}),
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
  if (mergedBar) {
    webContents.on("did-change-theme-color", (_event, color) => {
      if (color) window.setTitleBarOverlay({ ...overlayColors(color), height: BAR_HEIGHT });
    });
    // The menu bar is hidden with the title bar: Alt opens the menu instead.
    const tapped = altTap();
    webContents.on("before-input-event", (_event, input) => {
      if (tapped(input)) Menu.getApplicationMenu()?.popup({ window, x: 8, y: BAR_HEIGHT });
    });
    window.on("blur", () => tapped(null));
  }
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
  } catch (error) {
    const { code } = error as { code?: string };
    // A newer load replaced this one, the window closed, or another window reported it already.
    if (code === "ERR_ABORTED" || window.isDestroyed() || !address || quitting) return;
    address = null;
    await bridge.stop();
    // Only the code: the message holds the address with its token.
    await recover("The window could not load Studio.", code ?? "Unknown error");
  }
}

async function startStudio(): Promise<void> {
  try {
    const command = await launchCommand();
    if (quitting) return;
    const started = await bridge.start(command, app.getPath("home"));
    address = started;
    for (const window of BrowserWindow.getAllWindows()) void show(window);
  } catch (error) {
    if (!quitting) await recover("Studio could not start.", (error as Error).message);
  }
}

function startHint(): string {
  if (!runtime) return "Install Agent Forge first, or set the command that starts it in the settings file.";
  if (process.platform !== "win32") return "The settings file can name another Agent Forge to start.";
  return "Studio runs in WSL 2. If you do not have it, run wsl --install in PowerShell, restart Windows, and try again.";
}

async function recover(title: string, detail: string): Promise<void> {
  if (quitting) return;
  address = null;
  for (const window of BrowserWindow.getAllWindows()) void show(window);
  const { response } = await dialog.showMessageBox({
    type: "error",
    title: "Agent Forge Studio",
    message: title,
    detail: `${detail.slice(-1_500)}\n\n${startHint()}`,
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
    writeFileSync(settingsPath(), `${JSON.stringify(SETTINGS_TEMPLATE, null, 2)}\n`);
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
          accelerator: "CmdOrCtrl+R",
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
