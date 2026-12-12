# Builds and dependencies in Super-Agent threads

This page is for Studio users whose threads must build or test a project that needs downloaded dependencies, such as a Maven project. The Super-Agent itself is covered in [Super-Agent in Studio](studio-super-agent.md); the design is [ADR-052](../adr/052-dependencies-for-thread-builds.md).

## What a thread can reach

| Thread network | A thread's sandbox reaches | Use it when |
| --- | --- | --- |
| **No network** (default) | Nothing. Maven still resolves from your `~/.m2/repository`, mounted read-only. | You already built the project on this machine. |
| **Package registries only** | The package registries of the project's ecosystems, `GET` and `HEAD` only, through the sandbox proxy. | A thread adds a dependency, or this machine never built the project. |

Threads stay sandboxed in both modes. They never reach other hosts, your LAN or cloud metadata addresses, and they cannot change your Maven repository or read `~/.m2/settings.xml`.

```mermaid
flowchart LR
    T["Thread: mvn -q test"] --> Tail["~/.m2/repository, read-only"]
    T -->|"only in registries mode"| Proxy["Sandbox proxy"]
    Proxy --> Reg["Maven Central and the project's other registries"]
```

## Turn on registries for a folder

1. Open the Super-Agent and choose the gear button, **Thread settings**.
2. Under **Thread network**, pick **Package registries only** and choose **Save**.

The choice is kept for the folder across Studio restarts and applies to threads started after it. To set a default for every folder, add this to your user `agent-forge.toml`:

```toml
[super_agent]
thread_network = "registries"   # "off" (default) or "registries"
```

A project's own `agent-forge.toml` cannot set it, unless you listed the folder in `security.trusted_projects`.

## Check each thread with a build

Set **Check each thread with** in the same settings, for example `mvn -q test`. The check runs in a fresh copy of the repository with the same thread network. A thread is ready only when it passes.

## Maven details

Studio sets `MAVEN_OPTS` in the sandbox so Maven works without setup:

- Maven's home is the sandbox's writable home, so the local repository is created there.
- Your `~/.m2/repository` is a read-only tail of that repository. This needs Maven 3.9 or newer.
- In registries mode a generated `settings.xml` names the sandbox proxy, and downloads run one at a time.

Options you set yourself in `MAVEN_OPTS` are kept after these.

## When it fails

| You see | Cause | Fix |
| --- | --- | --- |
| Maven cannot resolve an artifact | The thread network is off and your `~/.m2/repository` lacks the artifact | Build once on your machine, or pick **Package registries only** |
| `status code: 403` from the proxy | The host is not a package registry of this project | None for threads: other hosts stay blocked |
| `Could not create local repository` | Maven older than 3.9 ignores some options, or the sandbox is not the native Linux one | Use Maven 3.9+, or run the build in the Agent panel |
| A Gradle build cannot download | Gradle is not covered yet | Run it in the Agent panel with network access |
