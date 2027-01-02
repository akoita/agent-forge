# Stay in control

Choose what the agent may do alone, and answer when it asks.

## What always holds

- Commands run in a sandbox. They can change the open folder, not the rest of your computer.
- The sandbox has no internet until it is allowed.
- Your keys never enter the sandbox.
- It asks before each change in a [connected service](connect-services.md), at every level.
- A command it types into a running shell is checked like any other command.
- A command is read the way a shell splits it. When what it runs is only known once it runs, the agent says so and asks, and "always allow" is not offered. The access level still applies: **Full access** lets it run, and so does a run where nobody can answer, unless it has read outside text. If you are asked often, tell the agent to write its commands out in full.

## Pick an access level

Choose the shield button under the prompt box.

| Level | The agent works alone, except that it asks before… | Good for |
| --- | --- | --- |
| Review each step | every command and edit | A project you cannot risk |
| **Ask at the boundary** (default) | deleting files, using the internet, pushing or rewriting Git history | Everyday work |
| Auto | the same, but it may delete files that Rewind can bring back, and download packages from the usual registries | Longer tasks |
| Full access | nothing inside the sandbox. It may also use the internet | Projects and tasks you fully trust |

The level is saved with the chat. Only you can change it.

Be careful with **Full access**. Text the agent reads, such as a web page or a file from someone else, can contain instructions meant to mislead it. With the internet open, it could send your files out.

## After the agent reads outside text

Once the agent has read something from outside your project, it asks more for the rest of the chat. Outside text is a web page or search, a connected service, an MCP server, or the output of a command run with the internet open. Package registries count as the internet.

It then asks you before it opens the internet or pushes, whatever the level and whatever you allowed before. If nobody can answer, the request is refused. The Super-Agent also asks before it lands work.

What this does not cover:

- A push started from inside a script's own code is not seen as one.
- Sites and MCP tools you already allowed keep working without a new question, and they can also send text out.
- While the internet is already open, a program the agent runs can still use it.

## Answer a request

![A request to run "rm README.md", with four answers](images/approval.png)

Read the command and the reason below it, then choose. **Details** names the rule that asked.

| Answer | Key | What it does |
| --- | --- | --- |
| Allow once | `Y` | Only this time |
| Always allow category | `A` | This kind of action, for the rest of this chat |
| Allow commands like this | `P` | Commands that match a pattern you can edit |
| Reject | `N` | Refuses. The agent is told, and looks for another way or stops |

Not sure? Reject and ask "why do you need this?". Nothing is lost.

**Keep these new files in the project?** means a command created editor settings or Git hooks, which programs on your computer may run later. They are already out of your project. Read them, then choose **Keep in the project** or **Leave them out**. If you do not answer, they stay out, and the turn receipt lets you [decide later](review-and-undo.md#files-to-check). After you choose **Leave them out** 3 times in one turn, more new files stay out without a question, and the receipt lists them. Files held while a subagent works show only in `agent-forge held`, not in the receipt of your turn.

![A request to keep a new editor file, .vscode/tasks.json, with its content and two answers](images/keep-files.png)

A card that starts with "Found since the last turn. It may be yours." can be about a file you made yourself. Choose **Keep in the project** then.

Agent Forge looks in the project's top folder only. If a subfolder has its own editor settings, add it to `~/.agent-forge/config.toml` and restart Studio:

```toml
[security]
protected_paths = ["packages/web/.vscode"]
```

After 3 refused steps in a row, or 20 in one turn, the turn stops and says why. Calls left over from that step do not run. Send a new message to go on.

- Only your own yes starts the count over. An action that needs no question does not.
- With nobody there to answer, the run stops at the third refused step.
- **Leave them out** is not a refused step, and **Keep in the project** does not start the count over.
- A thread that stopped this way is continued by you, not by the Super-Agent.
- If a thread stops this way while the Super-Agent is answering, it asks you before it starts or messages another one, has one resolve a clash or updates your branch, whatever the level. A swarm then starts no further member. Applying several threads that you asked for can still have a clashing one resolve itself.
- A message that was waiting for such a thread is not sent. The thread shows its text so you can send it again.
- Inside Code Mode, each refused call of a script counts.
- A subagent that stops this way stops the turn too.
- Refusals in a subagent that did not stop are not added to the turn's count.

**Allow package downloads?** means the agent needs the internet to install something your project uses. It opens only the usual package registries. While the internet is on, a line above the prompt box says so and has **Turn off**.

## Limit the cost

The cost of each turn is in its receipt, and a running turn shows it under the prompt box. To cap every turn, add this to `~/.agent-forge/config.toml`, on Windows in Ubuntu:

```toml
[agent]
max_cost_usd = 0.50
```

Restart Studio. A turn that reaches the limit stops and says which limit it was. The work so far is kept: choose **Continue with more budget** in Studio, or write `continue` in the terminal chat. Costs are estimates; the company's bill is what counts. Set a limit on your account there too.
