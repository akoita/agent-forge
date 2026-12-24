# Connections: let your agents use GitHub and other services

Connect a service once, and your agents can use it from `agent-forge run`, `agent-forge chat` and both agents in Studio. They read freely what you allow. They ask you before every change and show you its full content.

## Connect GitHub

**In Studio:** open **Extensions**, then **Connections**, and press **Connect** on GitHub. Paste a token when it asks for one. The card then shows what the agent may do.

**In a terminal:** run this in your project's folder:

```bash
agent-forge connections add github
```

It uses the token from `agent-forge auth login github`, `GITHUB_TOKEN` or `GH_TOKEN` if you have one. Otherwise it asks for a token and says which permissions it needs. When it is connected, it prints what the agent may do:

```text
GitHub is connected.
Limited to owner = octo, repo = app
Runs without asking: actions_get, actions_list, get_job_logs, get_label, issue_read, ...
Asks you each time: add_issue_comment, create_pull_request, issue_write, ...
```

That sign-in is also the one [**Open PR**](studio-land-threads.md#sign-in-to-github) uses, whichever asked for it first.

Then ask for what you want, for example "open an issue about this crash". The agent works only in the repository that the project's `origin` remote names.

In a public repository, the agent sees only text from people who can push to it. This keeps a stranger's issue from steering it.

## Connect any other MCP server

In Studio, use **Connect something else** in the same list. It follows the steps below. In a terminal, a server with an address, signing in through your browser:

```bash
agent-forge connections add tracker --url https://mcp.example.com/mcp --oauth
```

A server that runs on your computer, with a token it reads from a variable:

```bash
agent-forge connections add notes --token-env NOTES_TOKEN -- npx -y notes-mcp@1.2.0
```

1. For a local server, you see the exact command and confirm it. It runs on your computer, outside the sandbox, so connect only programs you trust.
2. You see the server's tools and choose which ones run without asking. The server's own "read-only" labels are only suggestions.
3. Every other tool asks each time.

To hold every call to one place, fix an argument: `--limit team=OPS`, or a fact about the project such as `--limit 'repo={repo.name}'`. The facts are `repo.host`, `repo.path`, `repo.owner` and `repo.name`. A tool that does not take the argument stays off.

## Connect a command-line tool

A tool such as `gh` can work for your agents with the sign-in it already has. Say which commands only read:

```bash
agent-forge connections add gh --program gh --read "issue list" --read "issue view" --read "pr view"
```

In Studio, choose **Connect something else**, then **Command**.

- Commands that start with those words run at once. Every other command shows in full and asks you.
- The program runs on your computer, outside the sandbox, with your account. It starts in an empty folder, without a shell, and gets no API key from your environment.
- If it reads its token from a variable, add `--token-env GH_TOKEN`. Agent Forge then keeps the token and passes it on.
- Accept only commands that cannot change anything, whatever follows those words. `api` is not one: `gh api` can also write.

When a service has an MCP server, prefer it. Its calls can be held to one repository, and a command-line tool's cannot.

## Manage connections

Studio and the CLI work on the same connections, so a change in one shows in the other. In Studio, each card has **Check**, **Sign in again** and **Remove**.

| Command | What it does |
| --- | --- |
| `agent-forge connections` | List your connections and the services ready to connect |
| `agent-forge connections show NAME` | Test one, and show what an agent may do with it in this project |
| `agent-forge connections review NAME` | Look at a server's tools again, or change a program's free commands. New or changed server tools stay off until you do |
| `agent-forge connections sign-in NAME` | Sign in again, or replace the token |
| `agent-forge connections remove NAME` | Disconnect, and delete the sign-in from this computer. For GitHub, **Open PR** is signed out too |

## What runs, what asks

```mermaid
flowchart TD
  C[The agent calls a service's tool] --> O{Offered, unchanged<br/>and inside the limits?}
  O -- no --> X[Refused, with the reason]
  O -- yes --> R{On the list of reads?}
  R -- yes --> G[Runs]
  R -- no --> P{Can a person answer?}
  P -- yes --> A[Shows the full content and asks]
  P -- no --> H{Named with --allow-change?}
  H -- yes --> J[Runs, and the journal records it]
  H -- no --> X
```

- No access level skips the question, not even **Full access**, and there is no "always allow".
- The **Deny** approval mode refuses every change.
- After the Super-Agent reads a service's text, merging, applying or pushing work asks each time in that chat.

In Studio, the request shows every value that would be sent, as plain text, with **Send** and **Don't send** (**Run** and **Don't run** for a command). Invisible characters are written out, so they cannot hide anything.

## Private details stay out

Before you are asked, Agent Forge checks the text for private details of your computer: home folders, the project's location, your account and computer names, and what looks like a secret.

- **First time:** nothing is sent, and the agent is told to rewrite the text.
- **If it sends them again:** the request names each one and marks it in the text, and you decide.
- **With nobody there:** the call stays refused.
- **Your saved keys and tokens** are never sent, even if you approve.

The check knows shapes and names, not meaning. Read the text before you say yes. Pull requests the agents open follow the same check.

## Runs with nobody there

In CI or a script, reads work and changes are refused. The run continues, and the agent reports what it could not do. To allow one kind of change for one run, name it:

```bash
agent-forge run --repo . --task "Open an issue for each failing test" --allow-change github:issue_write
```

Nobody reviews these changes before they happen. The run's journal records each one as `change_allowed_for_run`.

## Where your sign-ins are

Connections are in `~/.agent-forge/connections.json`. Tokens are in `credentials.json` and browser sign-ins in `mcp-oauth.json`, in the same folder. Only your account can read them. A token goes to its own service, and never to the model, the sandbox or a log.

`[connections] enabled = false` in your user config turns connections off. A project's own config cannot turn them on.

## When something fails

| Message | What to do |
| --- | --- |
| `Not signed in` | Run `agent-forge connections sign-in NAME` |
| `HTTP 401` or `403` | The token expired or lacks a permission. Sign in again with a new one |
| `It needs read and write access to Contents` or `Pull requests` | Add that permission to the token on GitHub, or sign in with a new one |
| `This project has no origin remote on github.com` | The connection works only in a project whose `origin` is on GitHub |
| `There is no program called ...` | Install the tool, or give its full path |
| `New: review it` or `Changed since you reviewed it` | Run `agent-forge connections review NAME` |

## Limits

- `agent-forge resume`, Super-Agent threads, subagents, the Python SDK and the hosted service get no connections.
- Browser sign-in returns to the computer Agent Forge runs on. When Studio runs on another machine, use a token.
- With nobody there, a command-line tool runs only its reads. `--allow-change` does not cover it.
- One command may take up to 120 seconds.
- Servers under `[mcp.servers]` keep [their own rules](extensions-and-mcp.md). There, **Full access** does skip the question unless you set `approval_mode = "prompt"`.

## Related

- [ADR-064](../adr/064-connections-are-core-and-changes-always-ask.md): the decisions behind these rules
- [Threat model](../security/threat-model.md), TM-17
