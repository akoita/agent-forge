import { existsSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import {
  app,
  BrowserWindow,
  dialog,
  ipcMain,
  Menu,
  net,
  session,
  shell,
  type IpcMainInvokeEvent,
  type MenuItemConstructorOptions,
  type MessageBoxOptions,
  type Session,
  type WebContents,
} from "electron";
import { runningAgents, StudioBridge, type StudioAddress } from "./bridge.js";
import {
  checksForUpdates,
  commandFromSettings,
  defaultCommand,
  SETTINGS_TEMPLATE,
  withChecksForUpdates,
  type LaunchCommand,
} from "./command.js";
import { editMenuFor } from "./editmenu.js";
import { installDeb, startWindowsInstaller } from "./installer.js";
import { isWebLink, linkLimiter, mayAskToPaste, mayUsePermission, originOf } from "./policy.js";
import { shippedRuntime } from "./runtime.js";
import { quitWarning } from "./quit.js";
import { altTap, overlayColors } from "./titlebar.js";
import { installerSuffix, matches, Updater, type Installer } from "./updates.js";

/** Studio's top bar without its bottom line. */
const BAR_HEIGHT = 39;
const mergedBar = process.platform !== "darwin";

const settingsPath = (): string => path.join(app.getPath("userData"), "desktop.json");
const preload = path.join(import.meta.dirname, "preload.cjs");
const startingPage = path.join(import.meta.dirname, "..", "static", "starting.html");

let address: StudioAddress | null = null;
let quitting = false;
let askingToQuit = false;
const mayOpenLink = linkLimiter();
const bridge = new StudioBridge((log) => void recover("Studio stopped.", log));

/** Windows, by the id of their page, with edits or a prompt that a restart would lose. */
const unsavedPages = new Set<number>();
let updater: Updater | null = null;
/** Quitting now would leave the system's package half installed. */
let packageInstalling = false;

const runtime = app.isPackaged ? shippedRuntime(process.resourcesPath, process.platform, process.env) : null;

async function launchCommand(): Promise<LaunchCommand> {
  const custom = existsSync(settingsPath()) ? commandFromSettings(readFileSync(settingsPath(), "utf8")) : null;
  return custom ?? (await runtime?.prepare()) ?? defaultCommand(process.platform, process.env);
}

/** The code editor's own Paste reads the clipboard: a Paste button at the pointer allows it once, as in Firefox and Safari. */
function confirmPaste(contents: WebContents, answer: (granted: boolean) => void): void {
  const window = BrowserWindow.fromWebContents(contents);
  if (!window?.isFocused()) return answer(false);
  let granted = false;
  const menu = Menu.buildFromTemplate([{ label: "Paste", click: () => (granted = true) }]);
  // The click can come just after the menu closes.
  menu.popup({ window, callback: () => setTimeout(() => answer(granted), 50) });
}

/** In memory only: the sign-in cookie ends with the app and never reaches the disk. */
function studioSession(): Session {
  const ses = session.fromPartition("studio");
  ses.setPermissionRequestHandler((contents, permission, callback, details) => {
    if (address && mayAskToPaste(permission, details.isMainFrame, details.requestingUrl, address.origin)) {
      return confirmPaste(contents, callback);
    }
    callback(address !== null && mayUsePermission(permission, details.requestingUrl, address.origin));
  });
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
    webPreferences: { session: studioSession(), contextIsolation: true, nodeIntegration: false, sandbox: true, preload },
  });
  const { webContents } = window;
  const { id } = webContents;
  webContents.on("did-navigate", () => unsavedPages.delete(id)); // A new page reports again.
  webContents.on("destroyed", () => unsavedPages.delete(id));
  webContents.setWindowOpenHandler(({ url }) => {
    if (isWebLink(url) && mayOpenLink()) void shell.openExternal(url);
    return { action: "deny" };
  });
  webContents.on("will-navigate", (event) => {
    if (originOf(event.url) !== address?.origin) event.preventDefault();
  });
  webContents.on("context-menu", (_event, params) => {
    const items = editMenuFor(params);
    if (items.length > 0) Menu.buildFromTemplate(items).popup({ window });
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

function ensureSettings(): void {
  if (!existsSync(settingsPath())) {
    writeFileSync(settingsPath(), `${JSON.stringify(SETTINGS_TEMPLATE, null, 2)}\n`);
  }
}

function projectPage(): string {
  return (JSON.parse(readFileSync(path.join(app.getAppPath(), "package.json"), "utf8")) as { homepage: string }).homepage;
}

/** Quit, asking first when that would stop an agent or lose work. */
async function askToQuit(unsaved: boolean): Promise<void> {
  if (quitting || askingToQuit) return;
  askingToQuit = true;
  try {
    // A Studio that does not answer must not keep the app open.
    const running = address ? await runningAgents(address).catch(() => 0) : 0;
    const detail = quitWarning(running, unsaved);
    if (detail) {
      const options: MessageBoxOptions = {
        type: "warning",
        title: "Agent Forge Studio",
        message: "Quit Agent Forge Studio?",
        detail,
        buttons: ["Quit", "Cancel"],
        defaultId: 1,
        cancelId: 1,
      };
      const window = BrowserWindow.getFocusedWindow();
      const { response } = await (window ? dialog.showMessageBox(window, options) : dialog.showMessageBox(options));
      if (response !== 0) return;
    }
    app.quit();
  } finally {
    askingToQuit = false;
  }
}

/** Only an installed app can replace itself. */
function createUpdater(): Updater {
  return new Updater({
    version: app.getVersion(),
    project: projectPage(),
    suffix: installerSuffix(process.platform, process.arch),
    folder: path.join(app.getPath("userData"), "update"),
    automatic: !existsSync(settingsPath()) || checksForUpdates(readFileSync(settingsPath(), "utf8")),
    fetch: (url, init) => net.fetch(url, init), // Through the system's proxy settings.
    running: async () => (address ? runningAgents(address) : 0),
    unsaved: () => unsavedPages.size > 0,
    install,
    onState: (state) => {
      for (const window of BrowserWindow.getAllWindows()) window.webContents.send("updates:state", state);
    },
    onFailure: (version, reason) => void updateFailed(version, reason),
  });
}

async function install(installer: Installer): Promise<void> {
  if (process.platform === "linux") {
    packageInstalling = true;
    try {
      await installDeb(installer);
    } finally {
      packageInstalling = false;
    }
    app.relaunch();
    return app.quit();
  }
  // Studio stops first, and the file is checked last: nothing comes between that and its start.
  quitting = true;
  await bridge.stop();
  try {
    if (!(await matches(installer))) throw new Error("The installer changed after it was checked, so it was not started.");
    if (process.platform === "win32") await startWindowsInstaller(installer);
    else {
      const problem = await shell.openPath(installer.file);
      if (problem) throw new Error(problem);
    }
  } catch (error) {
    quitting = false;
    address = null;
    void startStudio();
    throw error;
  }
  app.quit();
}

async function updateFailed(version: string, reason: string): Promise<void> {
  const { response } = await dialog.showMessageBox({
    type: "error",
    title: "Agent Forge Studio",
    message: `Agent Forge Studio was not updated to ${version}.`,
    detail: reason,
    buttons: ["Try Again", "Open Download Page", "Close"],
    defaultId: 0,
    cancelId: 2,
  });
  if (response === 0) void updater?.update();
  const notes = updater?.current.notesUrl;
  if (response === 1 && notes) void shell.openExternal(notes);
}

/** Answer Studio's own page only, never a previewed app inside it or the starting page. */
function handleRequests(): void {
  const handle = (name: string, answer: (event: IpcMainInvokeEvent, value: unknown) => unknown): void =>
    ipcMain.handle(name, (event, value: unknown) => {
      const frame = event.senderFrame;
      if (!address || !frame || frame !== event.sender.mainFrame || originOf(frame.url) !== address.origin) return null;
      return answer(event, value);
    });
  handle("app:quit", (_event, unsaved) => void askToQuit(unsaved === true));
  handle("updates:state", () => updater?.current ?? null);
  handle("updates:check", () => updater?.check());
  handle("updates:update", () => void updater?.update());
  handle("updates:cancel", () => updater?.cancel());
  handle("updates:unsaved", (event, unsaved) => void (unsaved === true ? unsavedPages.add(event.sender.id) : unsavedPages.delete(event.sender.id)));
  handle("updates:automatic", (_event, on) => {
    ensureSettings();
    writeFileSync(settingsPath(), withChecksForUpdates(readFileSync(settingsPath(), "utf8"), on === true));
    updater?.setAutomatic(on === true);
  });
}

function openSettings(): void {
  ensureSettings();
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
        process.platform === "darwin"
          ? { role: "close" }
          : { label: "Quit", accelerator: "CmdOrCtrl+Q", click: () => void askToQuit(false) },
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
    {
      role: "help",
      submenu: [
        { label: "User Guide", click: () => void shell.openExternal(`${projectPage()}/blob/main/docs/guide/README.md`) },
        { label: "What's New", click: () => void shell.openExternal(`${projectPage()}/releases`) },
        { label: "Report a Problem", click: () => void shell.openExternal(`${projectPage()}/issues/new?template=bug_report.md`) },
        // macOS has About in the app's own menu.
        ...(process.platform === "darwin" ? [] : [{ type: "separator" } as const, { role: "about" } as const]),
      ],
    },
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
    if (packageInstalling) return event.preventDefault();
    quitting = true;
    updater?.stop();
    event.preventDefault();
    void bridge.stop().finally(() => app.quit());
  });
  void app.whenReady().then(() => {
    app.setAboutPanelOptions({ applicationName: "Agent Forge Studio", applicationVersion: app.getVersion(), website: projectPage() });
    Menu.setApplicationMenu(buildMenu());
    handleRequests();
    if (app.isPackaged) updater = createUpdater();
    openWindow();
    void updater?.start();
    void startStudio();
  });
}
