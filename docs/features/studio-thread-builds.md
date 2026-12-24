# Builds and dependencies in Super-Agent threads

This page is for Studio users whose threads must build or test a project that needs downloaded dependencies or one public host, such as a Maven project or a test that fetches an image. The Super-Agent itself is covered in [Super-Agent in Studio](studio-super-agent.md). The designs are [ADR-052](../adr/052-dependencies-for-thread-builds.md) (thread network) and [ADR-055](../adr/055-thread-host-requests.md) (host requests).

## What a thread can reach

| Thread network | A thread's sandbox reaches | Use it when |
| --- | --- | --- |
| **No network** (default) | Nothing. Maven still resolves from your `~/.m2/repository`, mounted read-only. | You already built the project on this machine. |
| **Package registries only** | The package registries of the project's ecosystems, `GET` and `HEAD` only, through the sandbox proxy. | A thread adds a dependency, or this machine never built the project. |

Threads stay sandboxed in both modes. They never reach other hosts unless you allow one (see below), never reach your LAN or cloud metadata addresses, and cannot change your Maven repository or read `~/.m2/settings.xml`.

```mermaid
flowchart LR
    T["Thread: mvn -q test"] --> Tail["~/.m2/repository, read-only"]
    T -->|"only in registries mode"| Proxy["Sandbox proxy"]
    Proxy --> Reg["Maven Central and the project's other registries"]
```

## Turn on registries for a folder

1. Switch to the **Super-Agent**, then choose **Thread settings** under the prompt box. A card of a thread that stopped without a download it wanted has **Change thread network**, which opens the same panel at the right setting.
2. Under **Thread network**, pick **Package registries only** and choose **Save**.

The choice is kept for the folder across Studio restarts and applies to threads that start, or run again, after it. To set a default for every folder, add this to your user `agent-forge.toml`:

```toml
[super_agent]
thread_network = "registries"   # "off" (default) or "registries"
```

A project's own `agent-forge.toml` cannot set it, unless you listed the folder in `security.trusted_projects`.

## Allow one more host for a run

When a thread's command needs a public host its sandbox blocks, the thread asks you. Its card in the chat shows **Needs you** with the hosts and the reason, and the open thread shows the answer card:

> **Wants to reach upload.wikimedia.org.** Fetch the test image.

- **Allow for this run** adds only the named hosts to this thread's sandbox. The thread retries its command. The hosts stay allowed until this run ends, and the check of that run's work reaches them too. The next run, other threads and the check of several threads applied together start without them.
- **Decline** keeps them blocked. The thread goes on and reports what it could not check.
- If you do not answer within 10 minutes, the request counts as declined.

A thread asks for exact hostnames only, at most five at a time, never a wildcard or the whole network. The Super-Agent chat cannot answer for you. An allowed host can receive what the thread sends it, so allow only hosts you trust with this project's code.

## Check each thread with a build

Set **Check each thread with** in the same settings, for example `mvn -q test`. The check runs in a fresh copy of the repository with the same thread network, plus the hosts you allowed for the run it checks. A thread whose check fails is not ready. A check that runs longer than 30 minutes is stopped, and [the thread keeps its work, unchecked](studio-super-agent.md#bring-a-threads-work-into-your-checkout).

## Other build tools

Studio has no per-tool integrations. The agent's prompt states the sandbox's facts, and the model configures each tool from them:

- It may write only in the workspace, `$HOME` and the temp directory, all private to it. `$HOME` stays for the sandbox's lifetime. The native Linux sandbox empties the temp directory after each command, so the prompt tells the agent to keep logs under `$HOME`.
- The user database agrees with `$HOME`: the sandbox user's home in `/etc/passwd` is the sandbox's `$HOME`. A program that asks for its home that way, such as a JVM a build tool starts without the tool's own options, finds the same caches and proxy settings.
- Toolchains and package caches from your home, such as `~/.gradle/caches`, are mounted read-only.
- Your `~/.m2/repository` also shows in the sandbox's `$HOME`, at the same place. Large files there are links to your copy, and small files (16 KB or less) are private copies, because tools rewrite small status and metadata files in place. Any tool that reads it finds what you downloaded; its writes and new downloads stay in the sandbox.
- In registries mode, the proxy's host, port and credentials are in `HTTPS_PROXY`.

For example, with the network off a thread runs a Gradle wrapper build by copying your Gradle cache into `$HOME` and pointing `GRADLE_USER_HOME` at it. When a tool is missing, the agent asks you to install it.

## Maven details

Studio sets `MAVEN_OPTS` in the sandbox so Maven works without setup:

- Maven's home is the sandbox's writable home, so its local repository is the view of yours described above. Plugins with their own resolver, such as Quarkus's test bootstrap, find your artifacts too.
- A repository of more than 100,000 files gets no view. It becomes a read-only tail of the sandbox's empty repository instead, which needs Maven 3.9 or newer and which some plugins ignore.
- In registries mode a generated `settings.xml` names the sandbox proxy, and downloads run one at a time.

Options you set yourself in `MAVEN_OPTS` are kept after these.

## When it fails

| You see | Cause | Fix |
| --- | --- | --- |
| `command not found` for a tool that works in your terminal | The app started before you installed the tool, or your shell took over 10 seconds to start | Close Studio and open it again. The app reads `PATH`, and nothing else, from your shell when it starts |
| A version manager says no version is installed or chosen | Its folder is outside the ones the sandbox knows, or a variable moved it | Set the thread's check to call the version you want by its full path |
| Maven cannot resolve an artifact or plugin | The thread network is off and your `~/.m2/repository` lacks it, for example a test plugin when you never ran the tests | Build and test once on your machine, or pick **Package registries only**. The thread's report says so instead of retrying offline |
| `quarkus-bom ... (absent)` although you built the project | Your repository has more than 100,000 files, so it is only a tail, which Quarkus ignores | Pick **Package registries only**, or clean old versions out of `~/.m2/repository` |
| `status code: 403` from the proxy | The host is not a package registry of this project | Answer the thread's network request with **Allow for this run**, or tell the thread which host it needs |
| A download from an allowed registry still fails | The registry redirects to a file host outside the list, such as `storage.googleapis.com` for some Go modules. Anyone can store files on such a shared host, so it is never allowed by default | The thread is told which host was refused and can ask you. Choose **Allow for this run**, or download it once in your terminal |
| `UnknownHostException` or a name-resolution error for a host you allowed | The program, or a child process it started, ignores `HTTPS_PROXY`; the sandbox has no direct route | Nothing to do: the thread is told to give that program the proxy in its own settings. If it still fails, tell the thread which program makes the call |
| The thread says it cannot ask for network access | It is a read-only thread, which has no shell | Ask the Super-Agent to rerun the goal as an investigate thread |
| `Could not create local repository` | Maven older than 3.9 ignores some options, or the sandbox is not the native Linux one | Use Maven 3.9+, or run the build in the Agent panel |
| A JVM build fails with "insufficient memory" or "Not enough space" | The build needs more than `[sandbox] memory_limit` (default 2 GB). Without a user systemd manager, as on some WSL setups, the cap applies to each process | Raise `[sandbox] memory_limit`, for example to `"4g"` |
| A Gradle wrapper build tries to download Gradle | The thread network is off and the wrapper's Gradle version is not in `~/.gradle/wrapper/dists` | Run `./gradlew --version` once on your machine |
