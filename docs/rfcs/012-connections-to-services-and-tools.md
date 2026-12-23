# RFC 012 — Connections: One Managed Way to Use Services and Tools

**Status:** Accepted, step 1 built ([ADR-064](../adr/064-connections-are-core-and-changes-always-ask.md)) · 2026-12-23
**Related:** [ADR-044](../adr/044-mcp-2026-07-28-client-and-host-oauth.md) (MCP client and OAuth), [ADR-014](../adr/014-host-brokered-auth-and-git-push.md) (credentials stay on the host), [RFC-008](008-sandbox-permissions-for-coding-sessions.md) (sandbox permissions), [ADR-058](../adr/058-one-chat-with-a-role-per-turn.md) (landing asks in a shared chat)

**Reader:** a contributor who builds or reviews how agents reach outside services.

**Recommendation:** add *connections* to the core. A connection is one service you set up once: an MCP server or a command-line tool, with its sign-in and its limits. The CLI and Studio read the same connections and enforce the same rules.

## Problem

A user asked the Super-Agent for a GitHub issue. It answered that it had no GitHub tool and printed a command to paste. GitHub is one example. The same gap exists for any tracker, database or cloud tool.

| Today | Gap |
| --- | --- |
| The Agent can use MCP servers from `config.toml` | The Super-Agent gets none, and Studio cannot add one |
| OAuth and saved tokens exist | You set them up by editing files and running separate commands |
| MCP calls ask for approval | "Always allow" covers every server at once, and Full access skips the question |
| A server's tool list can be filtered by name | Nothing limits a tool to one project, or notices that a tool changed |
| A command-line tool such as `gh` runs only in the sandbox | It has no network or sign-in there, so it cannot work |

## Proposal

```mermaid
flowchart LR
  CLI[CLI] --> C
  ST[Studio] --> C
  SDK[Python SDK] --> C
  subgraph C[Core: connections]
    R[Registry<br/>what is connected] --> P[Policy<br/>read, change, limits]
    P --> G[Approval gate]
  end
  G --> H[MCP over HTTP]
  G --> S[MCP over stdio]
  G --> T[Command-line tool]
  K[(Credentials<br/>on the host)] --> H & S & T
```

The interfaces only draw. Adding a connection, signing in, classifying a call and deciding whether to ask are core functions.

### 1. Setting up

- You add a connection by name from a small catalog, or give a URL or a command. A repository can never add one ([ADR-044](../adr/044-mcp-2026-07-28-client-and-host-oauth.md) already drops MCP servers from an untrusted project file).
- Before a local server or tool runs for the first time, you see the exact command, untruncated.
- Agent Forge lists the tools it found. You see which ones it will run without asking.
- The catalog is data, not code: URL, offered tools, reads and limits. GitHub is its first entry.

### 2. Signing in

| Method | For | Kept in |
| --- | --- | --- |
| OAuth 2.1 with PKCE, in your browser | HTTP MCP servers that offer it | `~/.agent-forge/mcp-oauth.json` |
| A token you paste, one per connection | Other HTTP servers, and local servers | `~/.agent-forge/credentials.json` |
| The tool's own sign-in | Command-line tools | The tool's own store |

Files are readable only by you. A credential goes to its own connection and nowhere else: never to the model, a sandbox, a log or another connection.

### 3. Deciding what a call may do

Each call is one of three kinds. The rule is code, not the model's judgement.

| Kind | How it is recognized | What happens |
| --- | --- | --- |
| **Read** | On the connection's read list, which you accepted | Runs |
| **Change** | Everything else | Asks you, each time, with the full content |
| **Off** | Not offered, outside the limits, or changed since you accepted it | Refused, and the agent is told why |

- A server's own "read-only" label is a suggestion for the read list. It never decides by itself, because the MCP specification says to treat labels as untrusted.
- **Limits** fix an argument to a value from the project. For GitHub, `owner` and `repo` always come from the folder's `origin` remote. A tool that cannot take the limit is not offered.
- No access level and no "always allow" skips the question for a change. This includes Full access, which covers the sandbox and not other people's services.
- Results are marked as untrusted text. After the Super-Agent reads one, landing work asks each time, as in a shared chat.

### 4. When nobody is there to answer

| Where | A read | A change |
| --- | --- | --- |
| Studio, interactive CLI | Runs | Asks |
| `agent-forge run` in a terminal | Runs | Asks |
| Headless, CI, scheduled | Runs | Refused with a clear error; the run continues |
| Headless with `--allow-change <connection>:<tool>` | Runs | That tool only, for that run |
| Super-Agent threads, subagents | Not offered | Not offered; the chat that started them does it |

There is no way to allow every change. An allowance names the tool, applies to one run and is written to the run's journal.

### 5. Command-line tools

A connected tool runs on the host, because its sign-in is there. That is more access than a sandboxed command, so its rules are stricter:

- Only the program you connected runs. Arguments are passed as a list, with no shell, so `;`, `|` and `$( )` mean nothing.
- It starts in an empty folder with a small environment. Text such as an issue body goes in on standard input, so the tool needs no file of yours.
- A read is a command that starts with words you accepted, such as `issue list`. Every other command asks and shows every argument.
- An MCP server is the better choice when a service has one: its arguments are typed and can be limited.

A later option is to run the tool in the sandbox and add the credential in a proxy on the host. It gives better isolation, but the proxy has to decrypt the tool's traffic, so it needs its own design.

## Where the rules come from

| Rule | Source |
| --- | --- |
| Narrow tools, least privilege, checks in code, a person approves high-impact actions | [OWASP LLM03:2026, Excessive Agency](https://genai.owasp.org/llm2026/llm032026-excessive-agency/) |
| Show inputs before a call, confirm sensitive operations, treat labels as untrusted | [MCP specification, Tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) |
| Show the exact local command before it runs; ask again when a tool changes; one narrow token per server; prefer the remote server | [MCP, Local server security](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/local-server-security) |
| Tokens go only to the server they were issued for; ask for few scopes | [MCP, Security best practices](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices) |
| Keep credentials outside the agent's boundary | [Claude Agent SDK, Secure deployment](https://code.claude.com/docs/en/agent-sdk/secure-deployment) |
| One repository per session, after a real attack that moved private data into a public one | [Invariant Labs, GitHub MCP](https://invariantlabs.ai/blog/mcp-github-vulnerability) |

## Alternatives

| Option | Why not |
| --- | --- |
| A built-in tool per service | Works for GitHub and nothing else; every service would need code |
| Run any host command after approval | One approval could do anything your account can |
| Put the token in the sandbox | Any command there could read and send it |
| Leave it to `config.toml` | Works for the Agent only, and nothing shows what is connected |

## Order of work

1. **Core and CLI.** The connection registry, read and change rules, limits, headless behavior, `agent-forge connections`, and GitHub from the catalog. Both agents in Studio get it through the core.
2. **Studio.** Connect, sign in, test and remove in the Extensions view, and an approval card that shows what will be posted and where.
3. **Command-line tools**, under the rules in section 5.

Each step ships with its tests. Step 1 is done when the same request creates a GitHub issue from the CLI and from both agents in Studio, after one approval, and is refused in a headless run.
