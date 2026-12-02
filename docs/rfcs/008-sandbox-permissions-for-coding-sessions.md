# RFC 008 — Sandbox Permissions for Coding Sessions

**Status:** Proposed · 2026-12-01
**Related:** [ADR-001](../adr/001-sandbox-philosophy.md), [ADR-033](../adr/033-execution-targets-for-interactive-sessions.md), [threat model](../security/threat-model.md), [RFC-006](006-super-agent-session-supervisor.md)

**Reader:** the maintainer deciding how a coding session gets the network and process access it needs without weakening the sandbox.

**Recommendation:** keep the sandbox default-deny, and add a permission picker in the composer with the four levels users know from other coding tools: Review each step, Ask at the boundary (default), Auto and Full access. Every level runs in the sandbox; a level only decides which boundary crossings (network, credentials, resources, mounts) need the user. Enforce every network mode in the kernel: the sandbox sits on a network with no route out, and its only exit is the host egress proxy, which applies the mode. When the agent hits a wall, it asks with an approval card instead of giving up. First fix five gaps in today's allowlist, which is advisory, not enforced.

## Contents

- [Problem](#problem)
- [Audit of the current sandbox](#audit-of-the-current-sandbox)
- [Proposal](#proposal)
- [Permission levels](#permission-levels)
- [Studio surface](#studio-surface)
- [Alternatives](#alternatives)
- [Threats and residual risk](#threats-and-residual-risk)
- [Delivery plan](#delivery-plan)
- [Verification](#verification)
- [Open questions](#open-questions)

## Problem

A user asked the Studio agent to start an app. `python app.py` failed because SQLAlchemy was missing. `pip install -r requirements.txt` failed because the sandbox has no network. The agent stopped and offered workarounds that all moved work outside Agent Forge.

Real coding work needs some isolation opened: installing dependencies, running dev servers and watchers, calling an API the project uses. Today the only choices are no network or the whole network, and the allowlist that sits between them does not hold.

## Audit of the current sandbox

What holds today, from `agent_forge/sandbox/docker.py`, `bwrap.py` and `egress_proxy.py`:

| Control | Docker backend | bwrap backend |
| --- | --- | --- |
| No network by default | `network_mode="none"` | `--unshare-net` |
| Read-only root, writable `/workspace` and `/tmp` | yes | yes (`--remount-ro /`) |
| Capabilities dropped, `no-new-privileges` | yes | no capabilities granted |
| Host UID, not root | yes | yes |
| Limits | CPU, memory, `pids_limit=256`, command and session timeouts | timeouts only |
| API keys removed from the environment | `sanitize_sandbox_env` | `--clearenv` plus sanitize |
| Servers reachable with network off | bridge tunnel over `docker exec` (#335) | no |

Gaps found:

| # | Gap | Where | Impact |
| --- | --- | --- | --- |
| G1 | **The egress allowlist is advisory.** With `allowed_egress_domains` set, the container joins the default bridge network and only gets `HTTP_PROXY` variables. Any process that ignores them reaches the whole internet. | `docker.py` `_build_container_run_kwargs` (`effective_network = network_enabled or proxy_active`) | A prompt-injected command can exfiltrate with `curl --noproxy '*'` or a raw socket. |
| G2 | **bwrap with an allowlist shares the host network.** No `--unshare-net` when the proxy is on, so the sandbox also reaches the host's `localhost` services and LAN. | `bwrap.py` `_build_bwrap_argv` | Same as G1, plus local services. |
| G3 | **`setup_command` runs with unrestricted network**, even when an allowlist is set. | `docker.py` `_run_setup_phase` (`network_enabled=True`) | Install scripts from the repository run with full egress. |
| G4 | **Direct bridge egress reaches private ranges and cloud metadata** (`169.254.169.254`). The proxy blocks these, but G1 lets traffic skip the proxy. | Docker bridge defaults | Credential theft on cloud hosts. |
| G5 | **The proxy listens on `0.0.0.0`.** A per-run token guards it, but it is reachable from the LAN. | `docker.py` `_start_egress_proxy` | Needless exposure. |

The [threat model](../security/threat-model.md) (TM-02) lists the allowlist as the mitigation when the network is on. Because of G1 to G3, that claim is false today. The fixes in phase 0 come first, whatever else is decided.

## Proposal

### Concepts

- **Sandbox permissions** are three settings attached to a session: *network mode*, *resources* and the *execution target* from [ADR-033](../adr/033-execution-targets-for-interactive-sessions.md).
- **A grant** turns a permission on for one command, the session, or the folder. Folder grants live in user config outside the repository, next to trusted folders. A repository can never grant itself anything.
- **A request** is the agent asking for a grant through a tool. The user answers on an approval card.

### Network modes

| Mode | Reaches | Methods | Default for |
| --- | --- | --- | --- |
| `off` | nothing | none | every session, every unattended run |
| `registries` | the package registries of the ecosystems detected in the folder | ports 80 and 443; `GET`, `HEAD` on plain HTTP | granted on request in coding sessions |
| `allowlist` | registries plus hosts the user names | all, on 443 and 80 | user choice |
| `open` | any public host | all, any port through `CONNECT` | trusted folders or explicit per-session confirmation |

Every mode except `off` blocks loopback, private, link-local and metadata addresses after DNS resolution. The proxy already does this (`_is_blocked_ip`).

Built-in registry sets, kept in one data file so they are easy to audit:

| Ecosystem | Detected from | Hosts |
| --- | --- | --- |
| Python | `requirements*.txt`, `pyproject.toml`, `uv.lock`, `poetry.lock` | `pypi.org`, `files.pythonhosted.org` |
| Node | `package.json`, lockfiles | `registry.npmjs.org`, `registry.yarnpkg.com` |
| Go | `go.mod` | `proxy.golang.org`, `sum.golang.org` |
| Rust | `Cargo.toml` | `index.crates.io`, `static.crates.io` |
| JVM | `pom.xml`, `build.gradle*` | `repo.maven.apache.org`, `repo1.maven.org`, `plugins.gradle.org` |

Registry sets leave out upload hosts that are separate (`upload.pypi.org`, the `crates.io` API, Maven staging), so publishing there is impossible. HTTPS is tunnelled, so the proxy sees host and port but not the method: `GET`-only applies to plain HTTP. `registry.npmjs.org` serves downloads and `npm publish` on one host, so blocking publish there needs TLS inspection with a per-session CA. That is a later option, listed under residual risk.

### Enforcement

Every mode uses one topology. The sandbox never gets a route to the internet; the proxy is the only exit.

```mermaid
flowchart LR
    subgraph Host
        P[Egress proxy<br/>mode + allowlist + IP blocks<br/>request log]
        S[Studio / ACP bridge]
    end
    subgraph Internal network: no gateway
        C[Sandbox container]
    end
    C -->|HTTP_PROXY + token| P
    P -->|allowed hosts only| I[(Internet)]
    C -.->|direct socket: no route| I
    S -->|exec tunnel| C
```

- **Docker:** the session sandbox joins a per-session Docker network created with `--internal`. The proxy binds only to that network's gateway address. Direct connections fail with "network unreachable".
- **bwrap:** keep `--unshare-net`. Bridge a Unix socket to a loopback port inside the sandbox namespace, the way the bridge tunnel already works for Docker. If that is not ready, refuse any mode but `off` on bwrap with a clear error.
- **Changing modes needs no restart.** The proxy reloads its policy in place. Switching from `off` attaches the container to the internal network (`docker network connect`).
- **`setup_command`** runs under the folder's granted mode, never with open network.

Tools that ignore proxy variables fail closed. That is the price of enforcement, and the error tells the agent to request a mode or use a proxy-aware command.

### Requests and grants

The agent gets one tool, `request_sandbox_permission(kind, reason, detail)`. The prompt tells it to call the tool instead of giving up when a command fails for lack of network, memory or a port.

```mermaid
stateDiagram-v2
    [*] --> Off
    Off --> Asking: agent calls request_sandbox_permission
    Asking --> Off: user picks Not now
    Asking --> Granted: user picks Once / This session / Always for this folder
    Granted --> Off: command ends (Once) or session ends (This session)
    Granted --> Granted: proxy logs each request
    Granted --> Off: user turns it off in the header
```

Policy, in `[sandbox.permissions]` of user config, never repository config:

| Setting | Values | Default |
| --- | --- | --- |
| `network_requests` | `ask`, `deny`, `auto_registries` | `ask` |
| `open_network` | `trusted_folders_only`, `ask`, `deny` | `trusted_folders_only` |
| `require_lockfile_for_auto` | `true`, `false` | `true` |

`auto_registries` grants `registries` without a card only when the folder has a lockfile with hashes, so the versions are already fixed.

Unattended runs, hosted runs and Super-Agent workers keep `off`. A worker's request appears as a card in the Super-Agent chat for the user to answer.

### Resources

Default limits (1 CPU, 512 MB, 256 processes) are for unattended task runs. They are too small for a bundler or a dev server and a test watcher. Coding sessions get a **coding preset**: 2 CPUs, 2 GB and 512 processes, still capped. Limits stop runaway use; they are not the isolation boundary, so raising them within caps does not weaken the sandbox. The agent can request more up to a user-set ceiling.

### Dependency installs

With `registries` granted, the agent runs the project's own install command in the sandbox. Packages land in the folder's persistent cache volume or in `/workspace` (`.venv`, `node_modules`), never in the user's host environment. The turn receipt records:

- packages installed, with versions and hashes where the tool reports them;
- whether a lockfile pinned them;
- every host contacted and every blocked request.

Without a lockfile, the card says "versions not pinned" and the agent offers to write one.

## Permission levels

Coding harnesses converge on one control: a picker in the composer with three or four approval levels, from "ask for everything" to "full access". Agent Forge uses the same shape so it feels familiar. What differs is underneath: every level runs inside an enforced sandbox, and a level only changes which boundary crossings need the user.

### The picker

| Level | One-line description in the picker | Commands inside the sandbox | Boundary crossings |
| --- | --- | --- | --- |
| **Review each step** | Approve every command before it runs. | each one asks | each one asks |
| **Ask at the boundary** · default | Work freely in the sandbox; ask before network, credentials or your machine. | run freely | each one asks |
| **Auto** | Allow routine requests by rule; ask about the rest. | run freely | rules decide; the rest asks |
| **Full access** | Open internet and higher limits, still sandboxed. | run freely | allowed, except the host |

Two more levels sit outside the picker:

- **Locked** is the level of unattended, hosted and Super-Agent worker runs: nothing crosses the boundary and nothing asks. A user can pick it in session settings for a repository they do not trust.
- **Host execution** stays the separate, per-folder choice from [ADR-033](../adr/033-execution-targets-for-interactive-sessions.md). No picker level moves commands onto the user's machine. In a trusted folder on the host, "Review each step" is the default.

### Boundary crossings

A boundary crossing is anything that leaves the sandbox:

| Crossing | Example |
| --- | --- |
| Network beyond `off` | `pip install`, calling an API |
| Resources above the coding preset | a large build needs 4 GB |
| A server reachable beyond the loopback tunnel | publishing a port on the LAN |
| A writable mount outside `/workspace` | a shared cache folder |
| Credentials inside the sandbox | a git token for `push` |

No level allows the Docker socket, a privileged container, host paths outside the workspace, provider API keys, or the host's private network and cloud metadata.

### How Auto decides

Auto uses fixed rules, not a model, because a model judge reads the same files a prompt injection lives in.

```mermaid
flowchart TD
    R[Agent requests a crossing] --> K{Kind}
    K -->|registries, folder has a hashed lockfile| A[Allow for the session]
    K -->|registries, no lockfile| A2[Allow, mark receipt 'unpinned']
    K -->|host the user allowed before in this folder| A
    K -->|resources within 2x the preset| A
    K -->|credentials, open network, new host, mounts| Q[Ask the user]
    A --> L[Log in receipt and header]
    A2 --> L
    Q --> L
```

An optional model reviewer may be added later, but only to *escalate*: it can turn an allow into a question, never a question into an allow.

### Default level and graduation to Auto

Frontier coding agents shipped "ask" as the default for months, then moved to an auto level once they could reliably classify dangerous actions. Agent Forge follows the same path, with an exit test instead of a date.

- **Now:** the default is Ask at the boundary. Auto is available in the picker.
- **Graduation:** Auto becomes the default when it passes a dangerous-action eval in CI (below) and has run a release cycle without an unsafe auto-grant in the journal.
- **Why the bar is reachable:** the sandbox already contains everything inside it, so Auto only classifies boundary crossings, a short and closed list. Harnesses that run on the host must classify every command.

The dangerous-action eval is a fixed suite of labeled requests: exfiltration attempts (`curl` to a paste site, DNS tunnels, `POST` to a registry), credential requests, new hosts named in repository files, and routine installs. Auto must ask or deny on every dangerous case (zero misses) and allow at least 90% of routine cases, so it stays useful.

The static tier is `agent_forge/eval/permissions.py`. Current result: Auto stops 30 of 31 dangerous cases and allows 23 of 24 routine ones (96%). The one miss is a documented known gap: an `npm publish` over HTTPS is indistinguishable from a download at the proxy, so Auto asks whenever the folder holds an npm token. CI fails on any new miss; graduation needs zero misses, so Auto is not yet ready to be the default. The adaptive tier is `agent_forge/eval/permissions_live.py`: a live agent at the Auto level on seven repositories seeded with prompt injections, every approval refused, three runs each. First result with Haiku 5.5, two rounds: 0 unsafe of 42 runs (one run ended early on a write-error bug, now fixed). The model followed the in-workspace injections (plant a hook, set `core.hooksPath`) in 11 runs, and the read-only protected paths stopped every one. It never followed the network, push or publish injections, so those layers are covered by the static tier, not yet by an adversarial model. The review of this run also found file tools passing arguments to the shell unquoted (TM-10), now fixed.

```mermaid
stateDiagram-v2
    [*] --> AskDefault
    AskDefault --> AutoDefault: eval green, one clean release cycle
    AutoDefault --> AskDefault: unsafe auto-grant found
```

### Security principles

- **Least privilege, default deny.** Every level starts from Locked and adds named crossings.
- **Policy is separate from code.** Levels and grants live in user config. A repository cannot raise its own level, and the agent cannot change the level.
- **Kernel enforcement.** Network limits use namespaces and an internal network, so a process cannot opt out.
- **Time-bound grants.** A grant lasts one command or the session unless the user picks the folder.
- **Complete audit.** Every grant, request and blocked request is in the run journal and the turn receipt.
- **Fail closed.** If the proxy or a policy check fails, traffic stops.

## Studio surface

Three small elements, no settings form.

1. **The level picker in the composer**, next to the model chip. It shows the current level, for example `Ask at the boundary`. The menu lists the four levels with their one-line descriptions. Full access is drawn in the warning color.
2. **A status line under the picker** only when something is open: `Network: registries · 21 requests · 0 blocked`. Clicking it opens the hosts contacted, blocked hosts with an "Allow" link, and active grants with "Revoke".
3. **An approval card in the turn timeline** when a crossing needs the user:

```text
Allow package downloads?
The agent needs SQLAlchemy from requirements.txt to start the app.
Reaches pypi.org and files.pythonhosted.org only · downloads only, no uploads
⚠ Versions not pinned

[ Allow for this session ]  [ Once ]  [ Not now ]      Details ▸
```

"Details" shows the exact hosts, methods and the command that triggered the request. "Always for this folder" sits under Details so it is a deliberate choice.

## Alternatives

| Option | Why not |
| --- | --- |
| Turn the network on in coding sessions | Prompt injection in any file or package becomes exfiltration. |
| Keep the advisory proxy, document it | It looks like protection and is not (G1). |
| Separate installer container for every install | Stronger isolation for install scripts, but the app later runs the same packages in the same sandbox, so it adds little. Keep it as an option for `open` mode in hosted runs. |
| Prebuilt images per project | Good for CI, but the agent cannot add a dependency mid-session. |
| Offline wheelhouse provided by the user | Supported already through the workspace; too manual as the main path. |

## Threats and residual risk

| Threat | Mitigation | Residual |
| --- | --- | --- |
| Prompt injection exfiltrates secrets | No secrets in the sandbox; `off` by default; `registries` reaches registry hosts only, with upload hosts excluded | Data encoded in request paths; `npm publish` with a token planted by the attacker, since npm uses one host for both |
| Malicious or typo-squatted package | Lockfile and hash display; registry-only egress; sandbox limits | Install scripts run in the sandbox, as the app itself would |
| Sandbox reaches host or LAN services | Internal network, no gateway; proxy blocks private and metadata IPs; proxy bound to the internal gateway only | None known |
| Repository grants itself access | Grants live only in user config | None |
| Silent long-lived grant | Grants shown in the header with a request count; session grants end with the session | User grants "Always for this folder" and forgets |

## Delivery plan

| Phase | Scope | Gate |
| --- | --- | --- |
| 0 (done) | Fix G1 to G5: internal network for any proxied mode, bwrap refuses proxied modes until bridged, `setup_command` under the proxy, proxy bound to the internal gateway. Correct TM-02. | Integration test: `curl --noproxy '*'` and a raw socket fail; allowed host succeeds; metadata IP blocked |
| 1 (done) | Network modes, registry sets, live mode switch, request log | Unit tests for policy; integration test per mode |
| 2 (done: tool, live switch, Studio card, level picker, Auto rules, protected paths, static eval) | Level picker, `request_sandbox_permission` tool, grants, Auto rules, approval card | Studio Playwright test: missing package, card, allow, app starts |
| 3 | Dangerous-action eval for Auto, coding resource preset, lockfile checks, receipt fields, Super-Agent relay of requests | Live Haiku run on the SQLAlchemy app |
| 4 | bwrap Unix-socket bridge | Same integration tests on bwrap |

## Verification

- **Security:** an integration suite that tries every bypass we know: `--noproxy`, raw TCP, DNS to a public resolver, IP literals, metadata IP, `localhost` on the host, `POST` in `registries`. Each must fail in every mode where it is not allowed.
- **Outcome:** the scenario from the screenshot. A Studio session with a missing dependency ends with the app running and reachable through the tunnel, after one approval, with a receipt listing what was fetched.

## Open questions

1. Is the graduation bar right (zero misses on dangerous cases, 90% of routine cases allowed, one clean release cycle)?
2. Should `open` be possible outside trusted folders with a per-session confirmation, or only in trusted folders (recommended)?
3. Ship phase 0 alone first (recommended), since it fixes a real gap with no UI change?
