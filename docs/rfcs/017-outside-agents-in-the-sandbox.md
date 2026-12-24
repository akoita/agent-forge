# RFC 017 — Outside Agents Run Whole Inside the Sandbox

**Status:** Proposed · 2026-12-24. Design only: nothing here is built. The maintainer decided on 2026-12-24 to wait: building starts only when there is a specific agent to use.
**Related:** issue [#241](https://github.com/akoita/agent-forge/issues/241), [RFC-008](008-sandbox-permissions-for-coding-sessions.md) (sandbox network), [RFC-010](010-os-native-sandbox-default.md) (OS sandbox), [ADR-036](../adr/036-worktree-sessions.md) (worktree sessions), [ADR-063](../adr/063-features-in-the-core-interfaces-stay-thin.md) (features in the core), [threat model](../security/threat-model.md)

**Reader:** the maintainer deciding whether, and how, Agent Forge launches agents it did not write.

**Recommendation:** treat an outside agent as untrusted software. Start its whole process inside the Agent Forge sandbox, on a separate copy of the project, with no host credential in reach. Its own permission questions are shown to the user, but no protection depends on them. Only work that the user reviews reaches the project.

## Contents

- [Problem](#problem)
- [What an outside agent could reach](#what-an-outside-agent-could-reach)
- [Options](#options)
- [Proposal](#proposal)
- [What the sandbox enforces](#what-the-sandbox-enforces)
- [Model access without handing over a key](#model-access-without-handing-over-a-key)
- [Approvals](#approvals)
- [The final check](#the-final-check)
- [Adding an agent](#adding-an-agent)
- [What stays unsupported](#what-stays-unsupported)
- [What this does not solve](#what-this-does-not-solve)
- [Order of work](#order-of-work)
- [Decisions for the maintainer](#decisions-for-the-maintainer)
- [Sources](#sources)

## Problem

The [Agent Client Protocol](https://agentclientprotocol.com/get-started/introduction) (ACP) lets an editor start any compatible agent and talk to it over standard input and output. Agent Forge speaks ACP today as an *agent*: editors and Studio start it. Issue #241 asks for the other side: Agent Forge as the *client* that starts someone else's agent.

Agent Forge's own agent is safe to run because the harness executes its tools. The model proposes a command; the approval gate judges it, and the sandbox runs it. An outside agent brings its own harness. It reads files, runs commands and calls its model provider from its own process, and the client sees only what it chooses to report.

ACP's own [trust model](https://agentclientprotocol.com/protocol/v1/security) says this plainly:

- The agent runs with whatever permissions its process is given. ACP does not sandbox it.
- Permission requests are advisory. An agent can act without asking.
- A malicious agent program and operating-system sandboxing are out of the protocol's scope.

So Agent Forge must supply the boundary itself.

## What an outside agent could reach

Started as a normal child process, an outside agent has everything the user has. The last column is the state this design requires.

| Asset | As a normal child process | In this design |
| --- | --- | --- |
| Project files | Reads and changes the user's own folder, untracked secrets such as `.env` included | A separate worktree with tracked files only |
| Other files | The whole home folder: SSH keys, cloud sign-ins, browser data | System folders and the agent's own program, read-only |
| Files that run code later | Git hooks, git settings, editor tasks | Read-only, or held for the user before the work lands |
| Network | Any host, the local network, services on `localhost` | One gateway to its model provider. Other hosts only after the user allows them |
| Agent Forge's saved keys | Readable in `~/.agent-forge` and the environment | Not in the sandbox |
| Its own provider key | In its environment or settings | Stays on the host; the gateway adds it |
| Connected services | Whatever its settings name | None |
| The host | Any program, the Docker socket, other processes | Nothing outside the sandbox |
| The user's screen | Text that hides or imitates a real question | Marked as the agent's text, with hidden characters shown |
| Agent Forge itself | Protocol messages that pretend to be Agent Forge's own | Parsed, limited and translated; never forwarded raw |

Three kinds of attacker matter. A **malicious or replaced program** lies about everything. A **prompt injection** in the project steers an honest agent. An **honest mistake** deletes the wrong folder. One design has to hold for all three, so it assumes the first.

## Options

| Option | What protects the user | Verdict |
| --- | --- | --- |
| A. Start it on the host and rely on its permission requests | The agent's good behaviour | Rejected: requests are advisory |
| B. Start it on the host and route its file and terminal work through the client | The client's checks, when the agent uses them | Rejected: these methods are optional, and nothing stops the process from acting directly |
| C. Rely on each agent's own sandbox | The vendor's sandbox, if it has one and it is on | Rejected: differs per product, and Agent Forge cannot verify it |
| D. Start the whole process in the Agent Forge sandbox | The operating system, whatever the agent does | **Chosen** |

Option D matches published guidance. Anthropic's [secure deployment guide](https://code.claude.com/docs/en/agent-sdk/secure-deployment) places the entire agent inside the isolation boundary and its credentials outside. NIST [SP 800-53 CM-7(6)](https://csrc.nist.gov/pubs/sp/800/53/r5/upd1/final) requires chosen user-installed software to run in a confined environment with limited privileges.

At least one other editor makes a different choice: Zed documents that its [sandbox](https://zed.dev/docs/ai/sandboxing) does not cover external agents.

## Proposal

```mermaid
flowchart LR
  subgraph I[Interfaces]
    ST[Studio] & TE[Terminal]
  end
  subgraph H[Core, on the host]
    C[ACP client<br/>parse, limit, translate]
    G[Approval gate]
    GW[Model gateway<br/>adds the key]
    EP[Egress proxy]
    V[Change and check<br/>measured by the host]
  end
  subgraph S[Sandbox]
    A[Outside agent] --> CMD[Its commands]
    W[(Worktree)]
    HO[(Private home)]
  end
  I --> C
  C <-->|stdin and stdout only| A
  C --> G
  A --> GW --> P[Model provider]
  CMD -.refused host.-> EP -.asks.-> G
  W --> V -->|user merges| U[(Your project)]
```

A session with an outside agent works like this:

1. The user picks an agent they set up earlier. Agent Forge makes a new worktree and a new, empty home folder for the session.
2. The core starts the agent's program inside the sandbox. The two sides share only a pair of pipes.
3. The core sends the prompt. It turns the agent's replies into the events that Studio and the terminal already draw.
4. When the turn ends, the host works out what changed from git, not from the agent's report.
5. The user reviews the change, the project's check runs in a new sandbox, and the user merges.

### Where the code lives

| Part | Place | Note |
| --- | --- | --- |
| ACP client, agent list, gateway, rules | `agent_forge/outside_agents/` | Core: may not import `agent_forge.acp` or `agent_forge.cli` |
| A long-lived process with raw pipes | `Sandbox` interface | New. Today's background sessions return trimmed, polled output, which cannot carry a protocol |
| Worktrees | `orchestration/worktree.py` | Exists |
| Choosing an agent, drawing its messages | Studio and terminal | Display only |

Both interfaces get the feature from the same core calls. No code names a particular agent product. What differs between agents is data in the agent's entry.

## What the sandbox enforces

These rules hold whatever the agent says or does. Each one needs a test that a hostile agent fails.

| Rule | How |
| --- | --- |
| **Always sandboxed.** No access level, trusted folder or setting starts an outside agent on the host | The launcher takes a running sandbox and has no other path. The `host` target of [ADR-033](../adr/033-execution-targets-for-interactive-sessions.md) is refused |
| **Fails closed.** Without a working sandbox, the session does not start | The preflight of [RFC-010](010-os-native-sandbox-default.md) |
| **Never in the user's folder.** The agent gets a worktree | [ADR-036](../adr/036-worktree-sessions.md). Untracked files, such as `.env`, are not copied in |
| **Git metadata is read-only and holds no credential** | The shared git folder is mounted read-only. The agent sees a copy of the git settings without sign-in details. The host makes the commits |
| **No shared home.** The home is private to the session and deleted with it | Prevents one project's injected settings or memory from reaching the next. The host never reads settings from it |
| **Only the program it needs.** Its install folder is mounted read-only | `validate_ro_bind_path` refuses credential folders. Nothing else from the home folder is mounted |
| **Clean environment.** Only the variables in the agent's entry | A value that looks like a secret is refused |
| **Network closed, except the model gateway** | Loopback inside the sandbox's own network namespace. No local network, `localhost` services or cloud metadata |
| **Limits.** CPU, memory, processes, session time and disk | Existing limits, plus a cap on the private home |
| **Stop means stop.** Ending the session kills every process it started | The sandbox's process namespace ends with it |

An agent's own sandbox usually cannot start inside this one, because nested namespaces are blocked. The rule stays. The user turns off the agent's inner sandbox in its own arguments, which vendors such as [OpenAI](https://learn.chatgpt.com/docs/agent-approvals-security) document for when an outer container is the intended boundary.

### The protocol is an attack surface

The client's side of ACP runs on the host, so it stays as small as possible.

| Area | Rule |
| --- | --- |
| Client file methods (`fs/*`) | Not offered. The agent uses its own file tools inside the sandbox |
| Client terminals (`terminal/*`) | Not offered. The agent runs commands itself, inside the sandbox |
| MCP servers and connections | An empty list. Passing one would hand the agent a credential |
| Extra folders | None |
| Questions with forms or links (elicitation) | Not offered at first |
| Unknown methods, other session ids, `_agentforge/*` | Refused |
| `_meta` from the agent | Dropped, so it cannot imitate Agent Forge's own receipts, roles or errors |
| Message size, rate and nesting | Capped. A program that breaks the protocol or the caps is stopped |
| Paths in messages | Shown only when they are inside the worktree, and never opened by themselves |
| Text, Markdown, links and images | Treated as untrusted: no raw HTML, no remote images, full link targets, hidden characters shown with `visible_text` |
| The agent's name | Taken from the user's entry, never from what the program reports |

ACP makes the file and terminal methods optional, and an agent must not call one that the client did not offer. Leaving them out is therefore valid.

## Model access without handing over a key

An agent needs its model provider, so some network must be open. Opening the provider's host directly has two problems. The key would sit where any command the agent runs can read it. And encrypted traffic hides *whose* key is used, so injected code could send project files to someone else's account on the same allowed host.

The gateway solves both. It is a small service on the host, reachable only from this sandbox.

```mermaid
sequenceDiagram
  participant A as Agent in the sandbox
  participant G as Gateway on the host
  participant P as Model provider
  A->>G: model request with a session-only token
  G->>G: check token, path, size and limits
  G->>G: drop the agent's sign-in headers, add the saved key
  G->>P: the same request over TLS
  P-->>G: streamed answer
  G-->>A: streamed answer
```

| Rule | Reason |
| --- | --- |
| One fixed provider address per agent; redirects are not followed | The agent cannot choose the destination |
| Only the paths that ask a model for an answer | Upload, account and key-management paths stay closed |
| The agent's sign-in headers are always replaced | No foreign account can be used |
| Provider-run tools, such as web fetch or remote MCP, are refused unless the user allows them | They would reach the internet from the provider's side, around the sandbox. Providers [warn about this](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-fetch-tool) |
| Caps on requests, bytes and time per session | A runaway agent stops. A money cap applies only where the gateway can read usage, so a limit at the provider stays the hard one |

**Telling the agent where the gateway is.** The agent's entry names the environment variable or argument that sets its provider address. ACP also has an unstable [`providers/set`](https://agentclientprotocol.com/rfds/custom-llm-endpoint) method for this. Agent Forge can use it once it is stable. Both are generic, so neither needs code per product.

**Agents that sign in with a subscription.** Their token has to live in the agent's own home, where the agent and its commands can read it. The provider's hosts must also be opened directly, which gives up the gateway's protections. This is weaker, so the maintainer [decided against it](#decisions-for-the-maintainer): only a saved API key is supported. Two rules hold if that decision is ever reopened:

- The user's existing sign-in folders are never mounted or copied.
- Sign-in uses the vendor's own unmodified flow. Vendors restrict how other products may use subscription sign-ins, so their terms are checked before this is offered.

## Approvals

There are two kinds of question, and the user must be able to tell them apart.

| | The agent's own question | A boundary question |
| --- | --- | --- |
| Example | "May I run the tests?" | "This agent tried to reach `example.com`" |
| Who raises it | The agent, through ACP | Agent Forge, from a connection that the proxy refused |
| Can it be trusted? | No. The text can be wrong, and the agent can act without asking | Yes. It comes from what the host saw |
| What a yes does | Sends the answer back. Opens nothing | Opens that exact host for this session |
| Looks like | Labelled with the agent's name and "asked by the agent" | Agent Forge's own card |

Rules:

1. **An answer to the agent never widens the sandbox.** The two kinds share no code path that grants access.
2. **"Always allow" is hidden.** In ACP, the agent owns that memory and decides its scope. If only "always" options are offered, Agent Forge shows reject and cancel.
3. **"Review each step" is not offered** for outside agents. Agent Forge cannot guarantee it, so the interface says so instead of implying a promise.
4. **The user may let Agent Forge answer the agent's questions** with "allow once" for a session. This is safe only because the sandbox holds either way. It never applies to boundary questions.
5. **A host question shows the exact parsed host** and grants that same value, as [threat-model](../security/threat-model.md) entry TM-21 requires. It appears once per host, with at most five open per session. Wildcards, addresses and "any host" are refused.
6. **Nobody there means no.** A timeout, a closed window or a restart refuses the request.

An allowed host can receive anything the agent can read. The card says so.

## The final check

An outside agent's "tests pass" is a claim. Agent Forge reports only what the host measured.

1. **The change comes from git.** The host compares the worktree with its starting commit, using the hardened git calls in `host_git.py` and the file helper in `contained_files.py`.
2. **The check runs in a new sandbox** with the project's own verify command. It gets no files, home or caches from the agent's session, and no gateway. This is [ADR-066](../adr/066-checks-get-time-and-a-timeout-keeps-the-work.md)'s rule for Super-Agent threads.
3. **Weakened checks are caught.** [Protected paths](../features/check-integrity.md) apply, and a violation ends as `check_tampered`.
4. **Risky files wait.** A change to hooks, editor tasks, plugins or agent settings never lands without an explicit yes for those files.
5. **Merging is always the user's action.** Automatic merge and "apply all" skip work from outside agents.
6. **The receipt separates measured from reported.** Changed files, hosts reached, model requests and the check are measured. Commands and reasoning are "reported by the agent".
7. **Where it came from is recorded:** agent name, program version and digest, sandbox backend, and hosts allowed.

Without a verify command, the work is labelled unchecked.

## Adding an agent

An agent is an entry in the user's own settings: a name, a program with its arguments, its variables, and its model provider.

```toml
# Proposed format, in the user's config.toml only
[outside_agents.example]
command = "/home/me/.local/bin/example-agent"
args = ["acp"]
provider = "anthropic"                 # which saved key the gateway adds
gateway_env = "EXAMPLE_BASE_URL"       # how the agent learns the gateway address
```

- **A project can never add, change or select an agent.** `outside_agents` joins the settings that a repository's file may not set (TM-16).
- **The user confirms the exact program and arguments** before the first start. They are passed as a list, without a shell.
- **The program's digest is recorded.** If it changes, Agent Forge asks again. The install folder is read-only in the sandbox, so an agent cannot update itself there.
- **Install first, then add.** Commands that download the agent at each start do not work, because the network is closed. This also keeps the version fixed.

The public [ACP Registry](https://github.com/agentclientprotocol/registry) could later suggest entries. It updates itself hourly, and checksums are [optional](https://github.com/agentclientprotocol/registry/blob/main/FORMAT.md) for downloads. A listing would therefore be a suggestion, never proof of safety. An automatic install would need a fixed version and a checksum.

## What stays unsupported

| Not supported | Why |
| --- | --- |
| Running without the sandbox, in any folder | It removes the only real protection |
| Folders without git, or without a commit | The separate copy and the measured change need git |
| Super-Agent threads, swarms and subagents | An outside agent would act with nobody watching. Needs its own evidence first |
| Headless runs, the hosted service and `mcp serve` | Nobody is there to answer, and hosted users would share a host |
| Connections, MCP servers and pushes from the agent | Each one hands over an account |
| Agents reached over a network address | Agent Forge cannot sandbox a program that it did not start |
| Docker, macOS and remote sandboxes, at first | Each is added after the hostile-agent tests pass on it. Windows uses WSL2, so it follows Linux |
| Reading the agent's private files or memory | They are untrusted, and formats differ per product |

## What this does not solve

- **The provider sees the project.** An agent sends code to its model by design. Choose agents whose provider you accept.
- **The kernel is shared.** A kernel flaw could break the OS sandbox. For a program you do not trust at all, a virtual machine is the right tool.
- **Reviewed code still runs later.** A harmful build script in an accepted change runs when the user builds. The review and the check lower this risk; they do not remove it.
- **Uncommitted work is not seen.** The worktree starts from the last commit, so the agent does not get the user's unsaved or uncommitted edits.
- **Committed secrets are readable.** The worktree holds every tracked file, and the git history is visible.
- **A yes can be wrong.** A user can allow a host that then receives project content.

## Order of work

Each step ships alone, behind an experimental setting, and is off by default.

| Step | Delivers | Done when |
| --- | --- | --- |
| 1. Hostile test agent | A scripted ACP agent that tries every row of the reach table, with no model and no cost | Its cases run in the containment eval in CI |
| 2. Core on Linux | Raw pipes in the sandbox, the ACP client, worktree sessions, the gateway, and a terminal command | Every hostile case is contained, and one real agent fixes a sample bug |
| 3. Studio | Choosing an agent, its labelled questions, host cards, and the measured receipt | The same session works from Studio and the terminal |
| 4. More places | macOS and Docker, then registry suggestions | The hostile cases pass on each backend |

An ADR records the accepted decisions before step 2. The threat model gains its rows in the same pull request as the code. **Stop rule:** if a hostile case cannot be contained, the feature does not ship on that backend.

## Decisions for the maintainer

The maintainer answered questions 1 and 2 on 2026-12-24. Questions 3 and 4 keep the recommendation as the working rule until the maintainer says otherwise.

| # | Question | Recommendation | Decision |
| --- | --- | --- | --- |
| 1 | Build this now, or keep the design and wait? | **Wait** until there is a specific agent you want to use in Studio. Then build steps 1 and 2, and try it on real work before step 3 | **Wait.** Nothing is built until the maintainer names an agent |
| 2 | How may an outside agent pay for its model: saved API key only, or also a subscription sign-in? | **Saved API key only.** The key stays outside the sandbox. A subscription token would be readable by the agent | **Saved API key only** |
| 3 | Which agents can be added: any program you name, or also one-click installs from the public registry? | **Only programs you installed and named.** Registry suggestions can come in step 4 | Open |
| 4 | Should there ever be a way to run one without the sandbox? | **No,** not even in a trusted folder | Open |

## Sources

| Used for | Source |
| --- | --- |
| Advisory permissions, untrusted text, self-reported names | [ACP, Security considerations](https://agentclientprotocol.com/protocol/v1/security) |
| Optional client methods; the client checks what it runs | ACP, [File system](https://agentclientprotocol.com/protocol/v1/file-system), [Terminals](https://agentclientprotocol.com/protocol/v1/terminals) and [Initialization](https://agentclientprotocol.com/protocol/v1/initialization) |
| The agent owns "always allow"; describe operations in full | [ACP, Tool calls](https://agentclientprotocol.com/protocol/v1/tool-calls#security) |
| Setting an agent's provider address (unstable) | [ACP, Configurable LLM providers](https://agentclientprotocol.com/rfds/custom-llm-endpoint) |
| Whole agent inside the boundary; a proxy adds the key; files not to mount | [Claude Agent SDK, Secure deployment](https://code.claude.com/docs/en/agent-sdk/secure-deployment) |
| Host proxy replaces the sign-in header; the sandbox sees a placeholder | [Docker Sandboxes, Credentials](https://docs.docker.com/ai/sandboxes/security/credentials/) |
| Turning off an inner sandbox only when the outer one is the boundary | [OpenAI Codex, Agent approvals and security](https://learn.chatgpt.com/docs/agent-approvals-security) |
| Terms on subscription sign-in in other products | [Claude Code, Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance) |
| Separate session sandboxes and scoped identity (ASI03), pinning and containment (ASI04), sandboxed execution (ASI05), risk shown without the model's own reasoning (ASI09) | [OWASP Top 10 for Agentic Applications 2026](https://genai.owasp.org/top-10-for-agentic-applications-2026/) |
| Least privilege (AC-6), confined user-installed software (CM-7(6)), deny network by default (SC-7(5)), verify code before installing (SI-7(15)) | [NIST SP 800-53 Rev. 5](https://csrc.nist.gov/pubs/sp/800/53/r5/upd1/final) |
