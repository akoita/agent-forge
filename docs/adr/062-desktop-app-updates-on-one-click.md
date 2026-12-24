# ADR-062: The desktop app updates on one click

- **Status:** Accepted
- **Date:** 2026-12-23
- **Issue:** [#799](https://github.com/akoita/agent-forge/issues/799)
- **Deciders:** `@akoita`

## Context

[ADR-059](059-desktop-installers-ship-agent-forge.md) shipped installers without updates: the user finds the release, checks the file and runs it. That is easy to skip, and a security fix in a shipped package needs a new release of the app. The installers carry no paid certificate, so an update that runs by itself would have only GitHub to trust.

## Decision

1. **The app looks, the user decides.** It asks GitHub for the latest release at every start and once a day. It downloads and installs nothing before a click. A switch in **Settings** stops the daily look.
2. **The published checksum decides what runs.** The file must match its line in the release's `SHA256SUMS.txt`. It is checked after the download and again right before it runs.
3. **A restart costs no work.** The app waits until the bridge counts no running turn or thread (`GET /activity`) and no window holds unsaved edits or an unsent prompt. If it cannot tell, it does not restart.
4. **Each system installs its own way.** Windows runs the installer, which starts the app again. Debian and Ubuntu ask for the password in the system's dialog and use `apt`. macOS opens the disk image, and the user drags the app.
5. **The page gets one small bridge.** A preload script gives Studio's page the update state and six requests. Later, **Quit** became a seventh. This amends [ADR-057](057-electron-desktop-window.md), which had no preload script.

```mermaid
stateDiagram-v2
    [*] --> none
    none --> available: a newer release has this system's file
    available --> downloading: click
    downloading --> waiting: checksum matches
    waiting --> installing: no agent runs, nothing unsaved
    installing --> [*]: the new version starts
    downloading --> available: cancel or failure
    waiting --> available: cancel
    installing --> available: failure
```

### Alternatives

| Option | Why not |
| --- | --- |
| `electron-updater` | Its macOS path needs a signed app. The rest is a download, a hash and a start, which is little code to own |
| Install in the background, as browsers do | Needs a signature that a taken-over GitHub account cannot forge |
| Only a link to the release page | Leaves the choice of file and the checksum to the user |

## Security

- **What the checksum proves:** the file is the one the release workflow published. It does not protect against someone who can publish releases here, because they can replace both. The user's click and the visible version are the only guard there.
- **Fixed addresses:** the release page comes from the app's own package, and download addresses must be under it. The page cannot name a version, file or address.
- **Who may ask:** only the top frame of Studio's own origin. A previewed app in a frame is refused.
- **Agents cannot swap the file:** on Debian and Ubuntu, root copies the file and checks the copy, then installs that copy.
- **What GitHub learns:** the computer's address and that it asked. The app sends no account, key or usage data.

## Consequences

- An app installed before this version needs one more update by hand.
- A downloaded update carries no "from the internet" mark, so Windows should show no warning for it.
- A Studio that cannot start shows no button. The user installs the next version by hand.
- CI updates an installed app on Windows and Linux before each release. The macOS step is not tested there.

**Revisit when** the installers are signed, or when releases carry a signature the app can check without trusting the account that publishes them.

## Sources

- [Electron: context isolation](https://www.electronjs.org/docs/latest/tutorial/context-isolation) and [checking the sender of a message](https://www.electronjs.org/docs/latest/tutorial/security)
- [electron-builder: auto update](https://www.electron.build/auto-update)
- [GitHub: the latest release](https://docs.github.com/en/rest/releases/releases#get-the-latest-release)
