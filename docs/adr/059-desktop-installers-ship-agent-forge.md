# ADR-059: The desktop installers ship their own Agent Forge

- **Status:** Accepted, amended by [ADR-062](062-desktop-app-updates-on-one-click.md) (updates)
- **Date:** 2026-12-22
- **Issue:** [#242](https://github.com/akoita/agent-forge/issues/242)
- **Deciders:** `@akoita`

## Context

The desktop app ([ADR-057](057-electron-desktop-window.md)) is a window over `agent-forge studio`. It needed a Python, an installed `agent-forge` on the login shell's `PATH`, and a matching version. On Windows all of that had to be in WSL. An installer that leaves this to the user is not one.

## Decision

1. **The app carries a complete Agent Forge.** `scripts/build_desktop_runtime.py` puts the wheel and its packages into a standalone Python. The app and its Agent Forge always have the same version.
2. **On Windows the installer carries the Linux build.** At the first start of a version, the app sends it to WSL over stdin and unpacks it into `~/.local/share/agent-forge-desktop`. It removes older versions there.
3. **A command in the settings file wins** over the shipped Agent Forge.
4. **Three formats:** NSIS `.exe` for one user, `.deb`, and `.dmg`. There is no AppImage.
5. **The installers are not signed with a certificate**, and the app does not update itself without a click ([ADR-062](062-desktop-app-updates-on-one-click.md)). `SHA256SUMS.txt` covers each file.
6. **The release builds them**, installs each one and starts it before anything is published.

```mermaid
flowchart LR
    W[Agent Forge wheel + Studio UI] --> R[Standalone Python with every package]
    R --> D[.deb]
    M[Same build on macOS] --> G[.dmg]
    R -->|tar.gz| E[.exe]
    E -->|first start, over stdin| L[WSL home folder]
```

### Alternatives

| Option | Why not |
| --- | --- |
| Download Agent Forge at the first start | Needs a Python and a network, and can fail on a user's machine instead of in CI |
| Freeze it into one program | Hides the packages, and tools that start Python again break |
| Ship an AppImage | Ubuntu 24.04 lets a program use user namespaces only with an AppArmor profile, which a `.deb` can install and an AppImage cannot. Without it, Chromium's sandbox must be off |

## Security

- The Python packages are the ones in `uv.lock`, checked against its hashes.
- Python runs with `-I`: it loads the shipped packages only, never code from the current folder or `PYTHONPATH`.
- Electron's fuses stop the program from acting as a plain Node.js, reading `NODE_OPTIONS`, or loading code from outside its archive.
- Release builds restore no package cache.
- An unsigned installer asks users to click through a system warning. The guide tells them to check the checksum first.

## Consequences

- A download is about 145 MB instead of 100 MB.
- A security fix in a Python package needs a new release of the app.
- The macOS app is signed ad hoc, which Apple silicon requires, and is not notarized.

**Revisit when** the app has users beyond its maintainer: signing removes the warnings and makes automatic updates safe.

## Sources

- [Ubuntu: restricted unprivileged user namespaces](https://ubuntu.com/blog/ubuntu-23-10-restricted-unprivileged-user-namespaces)
- [Electron fuses](https://www.electronjs.org/docs/latest/tutorial/fuses) and [code signing](https://www.electronjs.org/docs/latest/tutorial/code-signing)
- [python-build-standalone](https://github.com/astral-sh/python-build-standalone), through [`uv python install`](https://docs.astral.sh/uv/concepts/python-versions/)
