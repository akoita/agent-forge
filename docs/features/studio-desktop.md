# Studio desktop app

Open Studio in its own window instead of a browser tab. The app starts Studio for you and stops it when you quit (`partial`: it runs from a checkout, and there is no installer yet).

## What it does

- Starts `agent-forge studio`, signs in, and shows Studio. You need no terminal, link or token.
- Stops Studio and its sandboxes when you quit, also after a crash.
- **File → New Window** opens a second window on the same Studio. Starting the app twice does the same.
- On Windows and Linux, Studio's top bar is also the title bar, in Studio's own theme. Tap **Alt** for the menu. macOS keeps its usual bars.
- Opens links, pull requests and previews in your normal browser.
- When Studio cannot start, shows the reason, with **Try Again** and **Open Settings File**.

The page is the same one your browser shows, so every [Studio feature](README.md) works.

## How to run it

**You need** Node.js 22 or newer, and `agent-forge` on your login shell's `PATH` ([getting started](../getting-started.md)).

```bash
cd apps/desktop
npm ci
npm start
```

A window opens with **Starting Agent Forge Studio…**, then Studio.

On Windows, run these commands in Windows, not in WSL. The app starts the `agent-forge` installed in your default WSL 2 distribution. The window waits until Windows can reach Studio, about a second after it starts in WSL.

## Choose the command

If `agent-forge` is in a virtual environment, name it in the settings file. **File → Open Settings File** creates and opens it.

```json
{ "command": ["/home/me/agent-forge/.venv/bin/agent-forge", "studio", "--ready-json", "--port", "0"] }
```

The command must keep `--ready-json`. Add any other [`agent-forge studio`](acp-and-studio.md) option, such as `--workspace`. Restart the app to apply it.

## Limits

- There is no installer or automatic update yet ([#242](https://github.com/akoita/agent-forge/issues/242)).
- The app does not install Agent Forge.
- It has not been run on macOS yet.
- The folder picker is Studio's own, not the system's. It shows the folders where Studio runs, which on Windows is WSL.

## How to test it

```bash
cd apps/desktop
npm test
npm run test:e2e
```

The second command needs a display (`xvfb-run -a` on a server), a built Studio UI, and `.venv/bin/agent-forge` or `AGENT_FORGE_BIN`.

## Related

- [ADR-057](../adr/057-electron-desktop-window.md): why Electron, and the security rules
- [ACP and Studio](acp-and-studio.md)
