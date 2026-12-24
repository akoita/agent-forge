# ADR-052: Dependencies for Thread Builds

- **Status:** Accepted
- **Date:** 2026-12-12
- **Issues:** [#636](https://github.com/akoita/agent-forge/issues/636)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-019](019-declarative-tool-approvals-and-egress-proxy.md) (egress proxy) and RFC-008 (network modes)

## Context

A Super-Agent thread runs in its own worktree and sandbox, with the network off and no writable cache. A project that needs downloaded dependencies could not build there: `mvn -q test` failed, threads finished unchecked, and applied work was untested.

Maven added a second problem. It ignores `HOME` and `HTTPS_PROXY`: its home is the JVM's `user.home`, which is the host user's home and read-only in the sandbox, and its proxy comes from `settings.xml`.

The fix must not weaken isolation. A thread runs unattended on model-written commands, so it must not reach arbitrary hosts, change the host's caches, or read the host's credentials.

## Decision

1. **Default stays off.** A thread's sandbox has no network unless the user turns it on for the folder. The session's own network settings never carry over to threads.
2. **Reuse the host's Maven cache read-only.** The native sandbox mounts `~/.m2/repository` read-only, as it already mounts `~/.cargo` and other toolchain directories, and passes it to Maven as a read-only repository tail (`maven.repo.local.tail`, Maven 3.9+). Artifacts the user already has resolve with the network off. `~/.m2/settings.xml`, which can hold credentials, is not mounted.
3. **Maven writes only inside the sandbox.** `MAVEN_OPTS` sets `user.home` to the sandbox's writable home, so the local repository lives there.
4. **Opt-in registries mode for threads.** `super_agent.thread_network = "registries"`, or **Thread network** in Studio's thread settings, gives worker and check sandboxes the existing `registries` mode: only the package registries of the project's ecosystems, `GET` and `HEAD` only, through the enforced egress proxy. Private, loopback and metadata addresses stay blocked.
5. **The setting is the user's.** A project's own `agent-forge.toml` cannot set `thread_network` (`PROJECT_HOST_KEYS`), and the Super-Agent has no tool to change it.
6. **One download cache per sandbox.** In registries mode the native sandbox keeps `/cache` in a private host directory for the sandbox's lifetime and removes it at stop. No cache is shared between threads, so one thread cannot plant an artifact for another.
7. **Maven through the proxy.** A generated `settings.xml` in the sandbox home names the proxy. Downloads run one at a time, because parallel transfers race on proxy authentication and fail with HTTP 407.

```mermaid
flowchart LR
    T["Thread sandbox"] -->|"default: no network"| Tail["Host ~/.m2/repository<br/>read-only tail"]
    T -->|"registries mode"| Proxy["Egress proxy<br/>GET/HEAD, registry hosts only"]
    Proxy --> Reg["repo.maven.apache.org, pypi.org, ..."]
    T --> Cache["/cache: private to this sandbox,<br/>removed at stop"]
```

This follows the allowlist model that other coding agents document for unattended runs: an off-by-default network with an allowlist of dependency hosts and read-only methods ([Codex agent internet access](https://developers.openai.com/codex/cloud/agent-internet)), and a proxy that every sandboxed process must pass ([Claude Code cloud environments](https://code.claude.com/docs/en/cloud-environments)).

## Consequences

- **Positive:** `mvn test` runs in a thread with the network off when the host already has the artifacts, and in registries mode otherwise. Both were run in the native sandbox for this change.
- **Accepted costs:** A thread can read the host's Maven artifact cache, including private artifacts the user downloaded. A registry still serves any public package, so registries mode trusts the project's build files, as a local build does. Each sandbox downloads what the host cache lacks again. Serial downloads are slower.
- **Limits:** The Maven help covers the native Linux sandbox. Other sandbox backends get registries mode where they support network modes, but not the generated `settings.xml` or the read-only tail.
- **Amended 2026-12-13 ([#665](https://github.com/akoita/agent-forge/issues/665)):** no further per-tool integrations. Other build tools, Gradle included, rely on the model: the prompt states the writable folders, the read-only host caches and the proxy in `HTTPS_PROXY`, and the native sandbox keeps a private `$HOME` and `/cache` for its lifetime with the network off too.
- **Amended 2026-12-21 (Super-Agent dogfood on a Quarkus project):** the read-only tail failed for Quarkus, whose test bootstrap resolves artifacts itself and ignores `maven.repo.local.tail`, so `mvn test` failed offline although the host had every artifact. The native sandbox now builds a *view* of `~/.m2/repository` in the sandbox's private home: the same folders, each file a symlink to the host's read-only copy, so any resolver reads the host's files and writes new ones only in the sandbox. Which caches get a view is a data table (`HOST_CACHE_VIEWS`); a cache whose files tools rewrite in place, such as Gradle's, stays a plain read-only mount. A repository over 100,000 files falls back to the tail. With the network off, `$HOME` is now one private folder for the sandbox's lifetime, as the #665 amendment states, instead of a fresh `/tmp` per command.
- **Amended 2026-12-22 (second petstore run):** Maven rewrites small files in place, such as `.meta/resolver-status.properties`, and a write through a symlink hit the read-only host file (`Read-only file system`). The view now copies files of 16 KB or less, up to 256 MB per view, and links larger ones. The host cache still cannot change.
- **Amended 2026-12-24 ([#903](https://github.com/akoita/agent-forge/issues/903)):** version managers get the same help. Their launchers are on the `PATH` but look up the installed versions in `$HOME`, which is private and was empty, so they refused to run. The native sandboxes now show each folder of a data table (`TOOL_FOLDER_VIEWS`) in the sandbox home. Its upper three levels are the sandbox's own, so a tool can add a version there; deeper folders are symlinks to the read-only mount. Nothing new becomes readable, and the host's folders cannot change. A folder that also holds a package cache stays out of the table, because its tool must write there. The generated `settings.xml` is now also written when a host is allowed for a thread that started offline, and writing it follows no symbolic link below the sandbox's folder.
- **Revisit when:** a shared, verified cache becomes worth its cost.
