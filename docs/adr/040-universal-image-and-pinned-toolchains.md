# ADR-040: One Universal Docker Image with Project-Pinned Toolchains

- **Status:** Accepted
- **Date:** 2026-12-08
- **Issues:** [#478](https://github.com/akoita/agent-forge/issues/478) · Epic [#474](https://github.com/akoita/agent-forge/issues/474)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-018](018-devcontainer-universal-mise-and-two-phase-setup.md), [ADR-039](039-os-native-sandbox-default.md), [RFC-008](../rfcs/008-sandbox-permissions-for-coding-sessions.md)

## Context

Docker sandboxes picked one image per language. Fixed images fall behind the versions projects pin. For example, the Go image ships Go 1.23, a project with `go 1.26` in `go.mod` fails, and the official `golang` base image sets `GOTOOLCHAIN=local`, so Go cannot fetch the newer release itself. A per-language image cannot cover dozens of languages and their versions.

Frontier cloud agents use one image instead:

- **Codex cloud** runs `codex-universal`, picks versions in settings, and runs setup scripts with internet access while the agent phase is offline by default ([docs](https://learn.chatgpt.com/docs/environments/cloud-environment.md)).
- **Claude Code cloud sessions** ship one image with Python, Node 20–22, Ruby, PHP, Java, Go and Rust, and install anything else in a setup script under the environment's network policy ([docs](https://code.claude.com/docs/en/cloud-environments)).

## Decision

1. **One universal image.** With `toolchain = "auto"` and the stock image, every project folder runs on `agent-forge-sandbox:universal`. It ships default runtimes (Python 3.13, Node 22, the latest stable Go, stable Rust) and `mise`. Go and Rust installers are verified against their published SHA-256 sums at build time. Per-language images remain only as explicit presets.
2. **Pins are read, never executed.** `agent_forge.sandbox.project_toolchains` parses `mise.toml`, `.tool-versions`, `.nvmrc`, `.node-version`, `.python-version` and `rust-toolchain(.toml)` on the host. Only a file whose purpose is to choose the version counts: the oldest version a manifest supports, such as the `go` line of `go.mod`, pins nothing, and the project runs on the image's toolchain (#982). The single-tool files are one data table, `VERSION_FILES`. Tool names and versions must match a strict pattern. Any tool mise knows is installed, through the backends that download release binaries (`core`, `aqua`, `ubi`, `github`, enforced with `MISE_ENABLE_BACKENDS`). Backends that run third-party scripts or package installs (`asdf`, `vfox`, `npm`, `pipx`, `cargo`, `go`, `gem`) are refused, and those pins are reported as skipped.
3. **Pins install on top of the defaults.** `mise use --global tool@version` installs the pins from `/tmp`, and mise shims come first on `PATH`, so a pin wins over the default runtime. mise never loads the project's own config during setup, so a hostile `mise.toml` cannot run hooks or plugins.
4. **Setup egress is per step and always proxied.**

   | Step | Runs project code | May reach |
   | --- | --- | --- |
   | Toolchain install | No | Read-only registries, the mise version index, GitHub releases, and the official download hosts of tools that publish elsewhere (Node, Go, Rust, Java, Ruby, Deno, Zig) |
   | `setup_command` | Yes | The session's network mode, or the read-only registries when the session network is off |
   | Agent session | Yes | The session's network mode (off by default) |

   Only the legacy `network_enabled = true` setting (no mode) keeps the unproxied network, because the user chose it. bwrap setup with the network off also gets the registries now, instead of `open`.
5. **devcontainer.json and repository Dockerfiles still win** (ADR-018).
6. **Images are published, labelled and kept fresh.** Every bundled image carries the label `org.agent-forge.dockerfile-sha256`. CI publishes each one to `ghcr.io/akoita/agent-forge-sandbox` as `<name>` and `<name>-<12 hex of that SHA>`. Studio pulls the second tag, keeps it only when the label matches the Dockerfile it ships, and otherwise builds locally with the label. A bundled image whose label is missing or different counts as stale: Docker sandboxes refuse it, and Studio offers to replace it. `sandbox.image_registry` sets the registry; empty always builds.
7. **Published images are signed (#491).** CI signs each pushed image by digest with Sigstore keyless signing, as the `sandbox-images` workflow on `main`. Studio runs `cosign verify` against that identity before it tags a pulled image. With `sandbox.image_signature = "auto"` (default) it verifies when `cosign` is installed; `"require"` also rejects images it cannot verify; `"off"` skips the check. A rejected image is deleted and the image is built locally.

```mermaid
flowchart LR
    R[Project files] --> U[Universal image with default runtimes]
    U -->|parsed on host| P{Pins?}
    P -->|no| S
    P -->|yes| T[Toolchain step: mise use --global, toolchain hosts]
    T --> S[setup_command: registries]
    S --> A[Session: network off]
```

## Consequences

- Any language or tool a project pins gets that version with no manual step, if mise can install it from a release binary on an allowed host. A tool hosted elsewhere fails setup with the refused host named; the fix is a devcontainer or a `setup_command` with an allowlist.
- Each session downloads its pinned toolchains again until a per-project cache lands (#478).
- The toolchain step can reach `github.com`, because mise and Python builds download from GitHub releases. No project code runs during that step.
- Docker `setup_command` with the network off no longer uses the open bridge network. It gets the read-only registries.
- Images built before labels existed count as stale once, so each user replaces each image they use one time.
- Published images are not signed yet. The label check catches version mismatches, not tampering; signing is a follow-up.
