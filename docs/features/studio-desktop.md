# Studio desktop app

Open Studio in its own window instead of a browser tab. The app starts Studio for you and stops it when you quit (`partial`: the installers are not signed).

## What it does

- Starts `agent-forge studio`, signs in, and shows Studio. You need no terminal, link or token.
- Stops Studio and its sandboxes when you quit, also after a crash.
- **Settings → Quit** closes the app and every window. It asks first when an agent is running, or when this window has unsaved files or an unsent prompt. **File → Quit** (`Ctrl+Q`) asks only about running agents. The window's close button does not ask.
- **File → New Window** opens a second window on the same Studio. Starting the app twice does the same.
- On Windows and Linux, Studio's top bar is also the title bar, in Studio's own theme. Tap **Alt** for the menu, which has **Help** too. macOS keeps its usual bars.
- Opens links, pull requests and previews in your normal browser.
- Right-click text or a field for **Cut**, **Copy** and **Paste**. In the code editor, choose **Paste**, then the **Paste** button that opens at the pointer: the page cannot read your clipboard by itself.
- Offers each new version in the top bar and [installs it on one click](#update-it).
- When Studio cannot start, shows the reason, with **Try Again** and **Open Settings File**.

The page is the same one your browser shows, so every [Studio feature](README.md) works.

## Install it

Download the file for your system from the [latest release](https://github.com/akoita/agent-forge/releases/latest). The app brings its own Agent Forge and Python, so you install neither.

| System | File | How to install |
| --- | --- | --- |
| Windows 10 or 11, 64-bit Intel or AMD | `.exe` | Set up [WSL 2](https://learn.microsoft.com/windows/wsl/install) first, then open the file. |
| Debian or Ubuntu, 64-bit Intel or AMD | `.deb` | `sudo apt install ./agent-forge-studio-*.deb` |
| macOS on Apple silicon | `.dmg` | Drag the app to **Applications**. |

The installers are not signed with a paid certificate, so your system warns you once. Check the file against `SHA256SUMS.txt` in the release first. Then:

- **Windows:** choose **More info**, then **Run anyway**.
- **macOS:** open the app, close the warning, then choose **Open Anyway** in **System Settings → Privacy & Security**.

A window opens with **Starting Agent Forge Studio…**, then Studio. On Windows the first start takes longer, because the app unpacks Agent Forge into `~/.local/share/agent-forge-desktop` in WSL. To let the agent run commands, [set up a sandbox](../getting-started.md#set-up-a-sandbox); on Windows, do it in WSL.

To remove it, uninstall the app like any other. On Windows, also remove the Agent Forge it unpacked in WSL:

```bash
rm -rf ~/.local/share/agent-forge-desktop
```

## Update it

When a newer release is out, **Update to** and its version show at the top right. The page icon beside it opens the release notes.

1. Click **Update to**. You can keep working while it downloads.
2. The app checks the file against the release's `SHA256SUMS.txt`, and deletes it if it does not match.
3. The app waits until no agent is running, your files are saved, and no prompt is half written. The button says what it waits for. The **×** beside it cancels.
4. The new version replaces the old one:

| System | What happens |
| --- | --- |
| Windows | The installer runs and starts the app again. |
| Debian or Ubuntu | The system asks for your password, then the app starts again. |
| macOS | The app quits and the disk image opens. Drag the app to **Applications**, choose **Replace**, and open it. |

While the new version installs, one message covers Studio, because the app stops Studio first. If it takes longer than 90 seconds, the message offers the download page and a way back to Studio.

Afterwards Studio opens [the same projects and conversations](studio-projects.md#after-a-reload-or-a-restart). Servers that an agent left running stop with the app. Your chats, keys and settings are in `~/.agent-forge` and stay.

The app asks GitHub for the latest release at every start and once a day. To stop that, open **Settings** and turn off **Look for updates daily**. **Check for updates** in the same menu still works. The choice is `checkForUpdates` in the [settings file](#use-another-agent-forge).

If an update fails, the app says why and stays on the old version. Choose **Try Again**, or **Open Download Page** to install the file by hand. Do that also when:

- you have version 0.22.0, which has no update button;
- Studio does not start, so there is no button to click;
- your own `agent-forge` from the settings file is older than the app. It cannot say whether an agent is running, so the app does not restart.

## Run it from a checkout

**You need** Node.js 22 or newer, and `agent-forge` on your login shell's `PATH` ([getting started](../getting-started.md)).

```bash
cd apps/desktop
npm ci
npm start
```

On Windows, run these commands in Windows, not in WSL. The app then starts the `agent-forge` of your default WSL 2 distribution.

## Use another Agent Forge

To start your own `agent-forge` instead, such as one in a virtual environment, name it in the settings file. **File → Open Settings File** creates and opens it.

```json
{ "command": ["/home/me/agent-forge/.venv/bin/agent-forge", "studio", "--ready-json", "--port", "0"] }
```

The command must keep `--ready-json`. Add any other [`agent-forge studio`](acp-and-studio.md) option, such as `--workspace`. Restart the app to apply it. With `"command": null`, the app uses its own again.

## Which tools the agent finds

At each start, the app's Studio asks your shell (`$SHELL`) for the `PATH` your terminal has. Commands, threads and their checks use it. No other variable is read, and the sandbox shows no extra folder because of it. If the shell does not answer within 10 seconds, Studio keeps the `PATH` it was started with.

An `agent-forge studio` you start in a terminal uses that terminal's `PATH`.

## Limits

- An app started from a checkout does not offer updates.
- On macOS you drag the new version into place yourself.
- There is no installer for ARM Linux, ARM Windows or Intel Macs, and none for other Linux families. Run it from a checkout there.
- There is no AppImage: Ubuntu 24.04 blocks the window's own sandbox in one, and the app does not run without that sandbox.
- The folder picker is Studio's own, not the system's. It shows the folders where Studio runs, which on Windows is WSL.

## How to test it

```bash
cd apps/desktop
npm test
npm run test:e2e
```

The second command needs a display (`xvfb-run -a` on a server), a built Studio UI, and `.venv/bin/agent-forge` or `AGENT_FORGE_BIN`.

## How to build an installer

You need [`uv`](https://docs.astral.sh/uv/) and Node.js 22. Each system builds its own installer.

```bash
npm --prefix apps/studio ci && npm --prefix apps/studio run build
python3 scripts/build_desktop_runtime.py
cd apps/desktop && npm ci && npm run package
```

The installer is in `apps/desktop/release/`. The Windows one ships the Linux Agent Forge: run the second command with `--archive` on Linux or in WSL, and copy `apps/desktop/build/runtime-*.tar.gz` to the same folder in Windows.

The [Desktop installers](../../.github/workflows/desktop-installers.yml) workflow builds all three, installs them, and starts the installed app. On Windows and Linux it then updates that app from a pretended release. Windows runners have no WSL distribution, so there it checks only that the window opens.

To run that update test yourself, install the app, then name its program and a newer installer. **It replaces the installed app.**

```bash
DESKTOP_APP="/opt/Agent Forge Studio/agent-forge-studio" UPDATE_FILE=/path/to/newer.deb npx playwright test update
```

## Related

- [ADR-057](../adr/057-electron-desktop-window.md): why Electron, and the security rules
- [ADR-059](../adr/059-desktop-installers-ship-agent-forge.md): what the installers contain
- [ADR-062](../adr/062-desktop-app-updates-on-one-click.md): how updates work, and what they trust
- [ACP and Studio](acp-and-studio.md)
