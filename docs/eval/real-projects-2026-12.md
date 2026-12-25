# Super-Agent threads on five real projects, December 2026

**Result:** a thread landed a checked change on all five projects, with **Thread network** off and with **Package registries only**: 10 of 10 runs. Before the fixes below, two of the five projects failed in at least one setting. No model was called.

This report is for maintainers who change the sandbox, the network modes or thread checks. It answers [#903](https://github.com/akoita/agent-forge/issues/903): does the environment, not the model, stop a thread on a real project? The [second part](#docker-sandbox-and-folders-with-several-projects) covers the Docker sandbox and folders with several projects.

## Results

Run on 2026-12-24 on Linux x86_64 with 4 CPUs, in the native sandbox (bubblewrap), three projects at a time. Every run starts from a fresh clone with an empty package cache.

| Project | Stack | Network | Result | Worker | Check | Asked for | Hosts reached |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [itsdangerous](https://github.com/pallets/itsdangerous) | Python | registries | landed | 3 s | 2 s | nothing | files.pythonhosted.org, pypi.org |
| | | off | landed | 8 s | 2 s | pypi.org, files.pythonhosted.org | files.pythonhosted.org, pypi.org |
| [cookie](https://github.com/jshttp/cookie) | Node.js | registries | landed | 19 s | 16 s | nothing | registry.npmjs.org |
| | | off | landed | 23 s | 18 s | registry.npmjs.org | registry.npmjs.org |
| [cobra](https://github.com/spf13/cobra) | Go | registries | landed | 16 s | 20 s | nothing | proxy.golang.org, sum.golang.org |
| | | off | landed | 26 s | 17 s | proxy.golang.org, sum.golang.org | proxy.golang.org, sum.golang.org |
| [hexyl](https://github.com/sharkdp/hexyl) | Rust | registries | landed | 17 s | 17 s | nothing | index.crates.io, static.crates.io |
| | | off | landed | 18 s | 14 s | index.crates.io, static.crates.io | index.crates.io, static.crates.io |
| [commons-csv](https://github.com/apache/commons-csv) | Java | registries | landed | 63 s | 55 s | nothing | repo.maven.apache.org |
| | | off | landed | 57 s | 44 s | repo.maven.apache.org | repo.maven.apache.org |

**Worker** covers the change and the worker's own run of the check. **Check** is the independent check in a second, fresh sandbox, so it downloads everything again.

## What broke and what fixed it

All four fixes are generic and merged in [#915](https://github.com/akoita/agent-forge/pull/915).

| Seen on | Problem | Fix |
| --- | --- | --- |
| hexyl | The version manager's command was found but reported no installed version, because it looks in the home folder and the sandbox's is empty | The sandbox home shows the folders of known version managers, from a data table |
| commons-csv, network off | After the host was allowed, the build still found no route: the generated proxy settings were only written for sandboxes that start with a download cache | The settings are written for every sandbox home |
| All | A thread never showed "Running checks"; it kept its last step for the whole check | The start of a check is published |
| Review of the second fix | The generated settings file was not tied to the sandbox's own folder | It is always written inside that folder |

## Docker sandbox and folders with several projects

**Result:** a folder with several projects lands in the native sandbox, as one repository and as a folder of repositories: 4 of 4 runs. In the Docker sandbox, 10 of 14 runs land, and each failure has a reason below. No model was called. This part answers [#979](https://github.com/akoita/agent-forge/issues/979).

Run on 2026-12-25 on the same machine. A folder holds the Python, Go and Rust projects of the list, each in its own subfolder. One thread changes all three, and its check runs each project's own command.

| Folder | Sandbox | Network | Result | Why not |
| --- | --- | --- | --- | --- |
| One repository | native | registries, off | landed, landed | |
| Folder of repositories | native | registries, off | landed, landed | |
| One repository | Docker | registries, off | landed, landed | |
| Folder of repositories | Docker | registries, off | landed, landed | |

In a folder that is not a repository, the thread works on Studio's private copy and its change is applied to the folder's files, not committed.

| Project | Sandbox | Network | Result | Why not |
| --- | --- | --- | --- | --- |
| itsdangerous | Docker | registries, off | **needs_you** twice | The project installs its tools in a devcontainer setup step, which does not run. The failed check now names the step: [#983](https://github.com/akoita/agent-forge/issues/983) |
| cookie | Docker | registries, off | landed, landed | |
| cobra | Docker | registries, off | landed, landed | Run again after the oldest Go it supports was no longer installed: [#982](https://github.com/akoita/agent-forge/issues/982) |
| hexyl | Docker | registries, off | landed, landed | |
| commons-csv | Docker | registries, off | **needs_you** twice | The build tool does not read the proxy from `HTTPS_PROXY`, so it downloads nothing. In the first run it stopped earlier, at a home it could not write to |

Containers started normally after the folder check of 0.25.2: 20 on the stock image and 4 on a project's own image, none refused and none left behind.

### What broke and what fixed it

| Seen on | Problem | Fix |
| --- | --- | --- |
| Go tests in Docker | Tests are compiled into the temporary folder and run from there. `/tmp` is 128 MB and its files cannot be run | `TMPDIR` is `/cache/tmp` when the package cache is mounted. Files could already be run from `/cache` |
| cobra in Docker | The thread failed with no reason: a reason that quotes a command with its flags was dropped as command-line advice | A reason with nothing else in it is kept |
| commons-csv in Docker | The build tool takes its home from the user database, which named a read-only folder | The container's `/etc/passwd` names the sandbox `$HOME` |
| Several projects in Docker, network off at the start | Home and temporary folder were in the 128 MB `/tmp`, too small for the downloads and builds after a host was allowed | Every Docker sandbox has the 1 GB `/cache`. The two offline runs were made again and land |
| cobra in Docker | The oldest Go version the project supports was installed as if it were pinned | Only a file whose purpose is to choose a version counts as a pin |
| A folder of repositories with cookie in it | Its install step looks for `.git`, which the copy left out | Each repository has a git folder with one commit. cookie and hexyl in one folder land in all four runs: native and Docker, both networks |

### Open problems

| Problem | Issue |
| --- | --- |
| Docker: a build tool that ignores `HTTPS_PROXY` reaches no host until the project configures it | Known limit |
| Docker: tools a devcontainer installs in its setup steps are missing. The agent and a failed check name the skipped steps | [How to add them](../configuration-recipes.md#a-devcontainers-setup-steps-do-not-run) |

## How to rerun it

You need Linux, `bwrap`, `git`, and the tools the projects use: `uv`, Node.js 22 with `npm`, Go with `make`, Rust with `cargo`, and a JDK with Maven (this run used JDK 21).

```bash
python -m agent_forge.eval.real_projects docs/eval/real-projects.toml --report-dir /tmp/real-projects
```

- **Expected:** exit code 0 and `landed` in every row. A full run takes about 12 minutes.
- **Exit 1:** at least one change did not land. `real-projects.json` holds the thread's status, its reason and the end of the failing output.
- **One project:** add `--only cobra`. **One setting:** add `--network off`.
- **A folder with several projects:** add `--only one-repository` or `--only folder-of-repositories`.
- **Docker sandbox:** add `--backend docker`. It needs the `agent-forge-sandbox:universal` image, built with `./scripts/build-sandbox.sh universal`. Expect the failures listed above until their issues close.
- **Behind a proxy:** add `--upstream-proxy "$HTTPS_PROXY"`. If it inspects TLS, name its certificate with `--env`, for example `--env NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt`.

It is not part of pull request checks, because it depends on public registries. Run it by hand before a release that changes the sandbox, the network modes or thread checks.

To add a project, add an entry to [`real-projects.toml`](real-projects.toml). The list is data: the eval's code names no language or build tool.

## Limits

- **The script is not a model.** It makes a fixed change, runs the check, and asks for each host a result says was refused. It shows that the environment lets a thread finish, not that a model finds the way.
- **Every host request is allowed at once.** A user has to answer them.
- **It calls the thread service that Studio uses, not Studio's screens.**
- **This machine reaches the internet through a proxy**, so the runs used `--upstream-proxy`, `SSL_CERT_FILE` and `NODE_EXTRA_CA_CERTS`. No download needed a host outside the registry list.
- **The Docker runs used a stand-in image.** This machine cannot build the shipped one, so the image held the same tools from their official images, plus a JDK and Maven. The shipped Dockerfile is built in CI, not here.
- **A folder with several projects is put together from the list.** It is not a project that was written as one repository, with a shared build or a workspace file.
- **Not covered:** macOS, Docker Desktop, gVisor, warm caches, and a thread that changes one project of a folder while its check runs in another folder.
