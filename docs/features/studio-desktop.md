# Studio desktop app

Open Studio in its own window instead of a browser tab. The app starts Studio for you and stops it when you quit (`partial`: the installers are not signed, and the app does not update itself).

## What it does

- Starts `agent-forge studio`, signs in, and shows Studio. You need no terminal, link or token.
- Stops Studio and its sandboxes when you quit, also after a crash.
- **File → New Window** opens a second window on the same Studio. Starting the app twice does the same.
- On Windows and Linux, Studio's top bar is also the title bar, in Studio's own theme. Tap **Alt** for the menu. macOS keeps its usual bars.
- Opens links, pull requests and previews in your normal browser.
- When Studio cannot start, shows the reason, with **Try Again** and **Open Settings File**.

The page is the same one your browser shows, so every [Studio feature](README.md) works.

## Install it

Download the file for your system from the [latest release](https://github.com/akoita/agent-forge/releases/latest). Releases after v0.21.0 have them. The app brings its own Agent Forge and Python, so you install neither.

| System | File | How to install |
| --- | --- | --- |
| Windows 10 or 11, 64-bit Intel or AMD | `.exe` | Set up [WSL 2](https://learn.microsoft.com/windows/wsl/install) first, then open the file. |
| Debian or Ubuntu, 64-bit Intel or AMD | `.deb` | `sudo apt install ./agent-forge-studio-*.deb` |
| macOS on Apple silicon | `.dmg` | Drag the app to **Applications**. |

The installers are not signed with a paid certificate, so your system warns you once. Check the file against `SHA256SUMS.txt` in the release first. Then:

- **Windows:** choose **More info**, then **Run anyway**.
- **macOS:** open the app, close the warning, then choose **Open Anyway** in **System Settings → Privacy & Security**.

A window opens with **Starting Agent Forge Studio…**, then Studio. On Windows the first start takes longer, because the app unpacks Agent Forge into `~/.local/share/agent-forge-desktop` in WSL. To let the agent run commands, [set up a sandbox](../getting-started.md#set-up-a-sandbox); on Windows, do it in WSL.

To update, install the newer file. Your chats, keys and settings are in `~/.agent-forge` and stay.

To remove it, uninstall the app like any other. On Windows, also remove the Agent Forge it unpacked in WSL:

```bash
rm -rf ~/.local/share/agent-forge-desktop
```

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

## Limits

- The app does not update itself.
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

The [Desktop installers](../../.github/workflows/desktop-installers.yml) workflow builds all three, installs them, and starts the installed app. Windows runners have no WSL distribution, so there it checks only that the window opens.

## Related

- [ADR-057](../adr/057-electron-desktop-window.md): why Electron, and the security rules
- [ADR-059](../adr/059-desktop-installers-ship-agent-forge.md): what the installers contain
- [ACP and Studio](acp-and-studio.md)
