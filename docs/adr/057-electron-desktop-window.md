# ADR-057: The desktop app is an Electron window over the Studio bridge

- **Status:** Accepted
- **Date:** 2026-12-22
- **Issues:** [#240](https://github.com/akoita/agent-forge/issues/240), [#241](https://github.com/akoita/agent-forge/issues/241), [#242](https://github.com/akoita/agent-forge/issues/242)
- **Deciders:** `@akoita`
- **Amends:** the desktop design in [RFC-004](../rfcs/004-studio-web-and-electron-editor.md), and the Milestone 16 pause in [ADR-032](032-evidence-gated-orchestration-and-core-package-boundary.md)

## Context

RFC-004 planned an Electron app that talks to `agent-forge acp` over stdio and brings its own terminal and file watcher. Since then the bridge behind `agent-forge studio` has gained projects, previews, a terminal, live file sync, checkpoints and worktrees. An stdio host would have to build all of these again.

New ways to build desktop apps have also appeared, so we compared them with Electron before starting.

## Decision

1. **The desktop app is a window.** It starts `agent-forge studio`, loads the page the bridge serves, and stops the bridge when it quits. Studio's features stay in `apps/studio/` and the bridge.
2. **The window is built with Electron.** The browser and the desktop app then run the same engine, the one Studio's tests run on.
3. **The bridge gets a host mode.** `agent-forge studio --ready-json` prints its address as one JSON line and stops when stdin closes.
4. **Milestone 16 resumes** before Milestone 19 closes.

```mermaid
sequenceDiagram
    participant D as Desktop app
    participant B as agent-forge studio
    participant P as Studio page
    D->>B: start with --ready-json --port 0
    B-->>D: one JSON line: address and token, over the private pipe
    D->>P: load the address, token in the fragment
    P->>B: sign in, then ACP and workspace requests
    D->>B: close stdin on quit, or by crashing
    B->>B: stop sandboxes and exit
```

### Why Electron

| Option | Reuses Studio's page | Engine | State in December 2026 |
| --- | --- | --- | --- |
| **Electron 45** | Yes | Chromium on every system | Mature |
| Tauri 2.13 | Yes | WebView2, WKWebView or WebKitGTK, by system | Stable. A bundled Chromium is alpha in 3.0 |
| Electrobun 2.0 | Yes | System engine, or bundled Chromium | Stable since 2026, small ecosystem |
| Deno desktop 2.9 | Yes | System engine, or bundled Chromium | Experimental |
| Wails 3.1 | Yes | System engine | Stable since October 2026 |
| Rune | No, a rewrite in Rust | Its own GPU renderer | No release yet, no full code editor |
| Lynxtron 0.0.34 | No, a rewrite in Lynx | Its own renderer | No Linux windows yet |

We loaded the same Studio build in a minimal Electron 45.8 window and a minimal Tauri 2.13 window, and scrolled an 8,000-line file with the same mouse wheel input, three times each:

| Measure (Linux, no GPU) | Electron | Tauri with WebKitGTK |
| --- | --- | --- |
| Frames per second while scrolling | 60 | 21 to 26 |
| Memory of all app processes | 421 to 444 MB | 681 to 696 MB |
| Size before packaging | 275 MB (94 MB compressed) | 6 MB, plus the system's WebKitGTK |

The test machine had no GPU, so a real desktop will narrow the scrolling gap. Windows was not measured; Tauri uses a Chromium engine there.

### Security rules

- The page gets no Node.js, and a preload script only for updates ([ADR-062](062-desktop-app-updates-on-one-click.md)) and to ask the app to quit: `contextIsolation`, `sandbox`, `nodeIntegration: false`.
- The window stays on the bridge's origin. Other links open in the user's browser, `http` and `https` only, at most one per second.
- Only Studio's origin may write to the clipboard or show notifications.
- The page never reads the clipboard by itself, because Studio shows untrusted output. When it asks to, as the code editor's own **Paste** does, a **Paste** button opens at the pointer, and choosing it allows that one read. The keyboard and the right-click menu use the system's own paste and ask for nothing.
- Every other permission is refused.
- The token travels over the child process's pipe, never on a command line or in a log. The sign-in lives in memory and ends with the app.
- `--ready-json` accepts loopback hosts only.

## Consequences

- Every Studio feature works in the desktop app at once, including the folder picker, live file sync and the terminal.
- On Windows the bridge runs in WSL 2 while the window is a Windows app. Closing stdin ends the bridge there too, which killing `wsl.exe` does not guarantee.
- The download is about 100 MB, and Electron needs a major upgrade about every eight weeks. Dependabot opens the updates.
- The installers bring their own Agent Forge ([ADR-059](059-desktop-installers-ship-agent-forge.md)).
- [#241](https://github.com/akoita/agent-forge/issues/241) no longer needs an stdio host or `node-pty`. Launching other ACP agents belongs in the bridge, where the browser gets it too.
- The shell is small, so replacing it stays cheap.

**Revisit when** Tauri's bundled Chromium is stable, or Rune has a stable release with a code editor and terminal.

## Sources

- [Tauri 3 CEF runtime](https://v3.tauri.app/develop/cef/) and [Tauri releases](https://github.com/tauri-apps/tauri/releases)
- [Electrobun compatibility](https://docs.electrobun.dev/electrobun/guides/compatability/)
- [Deno desktop comparison](https://docs.deno.com/runtime/desktop/comparison.md)
- [Rune](https://github.com/anomalyco/rune) and its [code editor answer](https://github.com/anomalyco/opencode-rune/issues/3892)
- [Lynxtron](https://lynxjs.org/next/blog/lynxtron)
- [Electron alternatives 2026](https://dawloom.com/blog/electron-alternatives/), for the Wails status
