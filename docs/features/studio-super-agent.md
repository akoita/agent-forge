# Super-Agent in Studio

The Super-Agent takes a message in Studio's chat, splits your goal into worker threads, runs each in its own git worktree and reports back. This page covers using it in Studio; [Terminal chat](interactive-chat-and-sessions.md#hand-work-to-the-super-agent) has it too, and the [Super-Agent and systems](super-agent-and-systems.md) page covers the CLI, `system.yaml` and limits.

## What it does

Studio has one chat and two agents. The switch at the left of the prompt box picks who takes your next message; `Ctrl+Shift+A` (`Cmd+Shift+A` on a Mac) flips it.

| | Agent | Super-Agent |
| --- | --- | --- |
| Works | With you, in your folder | For you, in parallel |
| Changes go to | Your files, as you watch | Separate copies, until you land them |
| Best for | One task you want to follow | Several tasks, or work you do not want to watch |

Switching sends nothing. Your draft, attachments, open panels and place in the conversation stay as they are, and each conversation remembers its last choice. New conversations start on the Agent. Both agents see the whole conversation, so "do the same for the other module" works after a switch. Each prompt says who took it once both have.

Approvals do not carry over from one agent to the other. Once the Agent has taken a turn, the Super-Agent asks you each time before it merges, applies, commits, pulls or opens a pull request ([ADR-058](../adr/058-one-chat-with-a-role-per-turn.md)).

Ask it about the code and it answers from the files itself, with three read-only tools: `read_file`, `list_directory` and `search_code`. They stay inside the folder and skip git-ignored files. They refuse `.git` and files that usually hold secrets, such as `.env`, `*.pem` and SSH keys. The Super-Agent cannot edit files or run commands, so changes and test runs still go to threads. It also reads pasted images and, at Full access, the web: see [Super-Agent web access and images](studio-super-agent-web.md).

A **thread** is one ticket that a worker runs in its own git worktree. When the worker finishes, the check command runs and Studio commits the work on the thread's own branch, without asking. Landing that branch is a separate step: by default the thread waits as **Committed** until you choose **Apply all**, **Merge** or **Open PR**. Research, review and investigate threads change nothing, so they end **Answered**, with no Merge or Apply.

```mermaid
flowchart LR
  U[You ask in the chat] --> S[Super-Agent]
  S -->|start_thread| W[Working]
  W --> C[Checking]
  C -->|check passes or none set| R[Committed on its branch]
  C -->|check fails| N[Needs you, work kept]
  N -->|Check again| C
  C -->|check runs out of time| U[Committed, unchecked]
  N -->|Let it run, Try to fix or a message| W
  R -->|Merge, or policy merge| M[Merged]
  R -->|Open PR, or policy pull_request| P[Pull request open]
  M -->|Review diff any time| M
```

1. Ask for a change, for example `Add subtract() to calc.py with a test, and a multiply() too`. The Super-Agent starts one thread per independent change.
   Each thread reserves its token budget (`super_agent.thread_max_tokens`) while it may run, out of the folder's total (`super_agent.max_total_tokens`). A thread that does not fit shows **Queued** and starts on its own when a running thread ends; **Let it run** starts it at once, above that total. You can also ask the Super-Agent, which asks you to approve. A thread still queued when Agent Forge closes waits for **Let it run** after a restart.
2. Follow each thread on its card in the chat. Under each Super-Agent reply that used a tool, one line shows what the reply itself cost. The card shows the title, a live status, the step the worker is on and the elapsed time. When threads finish, an update at the end of the chat says what is committed, merged, or waits for you. Threads that an earlier chat started stay out of it: one line says how many of them need you, wait to be merged or failed, and **Show them** opens their cards. The **Chat** button on the activity bar pulses while threads work and shows how many need you.
3. Open any thread at any time from its card, or from **Threads** in the top bar, which also shows live status counts. It opens as a tab beside the chat, so you can talk to the Super-Agent and to several threads in parallel. Drag the divider between the chat and the thread to resize them; double-click it to reset. Studio remembers the width for each folder. You see its live steps, the tokens and cost of all its runs, the worker's report, the full conversation and its instructions. While a command runs, the thread shows how long it has run, when it stops by itself, how much it downloaded and the last lines it printed. When nothing was printed or received for a minute, it says that the command may be stuck. `/threads <id>` in terminal chat shows the same. Close a tab with its **×**; **New** starts a fresh conversation, and threads keep running.
4. In a thread, use its own message box, marked **To this thread only**, to steer it. It is the same box as the Agent's, with `@` context and the model chip. A message to a running thread waits until its current attempt ends, and then the thread runs again with it. Until then, **Remove** beside it takes it back. Sending the running attempt's newest message again does nothing, so a double send cannot restart finished work. A message to a finished thread, even one already applied or merged, runs that same thread again from your current files with your note, so follow-ups on one subject stay in one thread. A failed or cancelled thread continues in a new thread, from the work it kept, if any. If Agent Forge stopped while the thread ran, the new one starts from its files and its finished steps.
5. Use **Review diff** to see what a thread changed, before or after it merged. The diff survives the merge: Studio keeps the change under `refs/agent-forge/tickets/<id>/` before it deletes the thread's branch.

   Studio deletes a thread's local branch once nothing on it is left to land: after **Merge**, after the whole change is applied, and once its pull request merges on GitHub. A message that re-runs a finished thread deletes the earlier run's branch only when the re-run commits its own. When you stop the re-run, the thread goes back to the earlier work, with **Open PR**, **Apply** and **Merge** as before. When the re-run fails, **Use earlier result** does the same. Only branches under `super_agent.worktree_branch_prefix` (default `agent-forge/super`) are touched, and remote branches never.
6. Use **Stop** on a running thread, or **Let it run** on one that waits for your approval.
7. To copy, hover a message and use its copy icon, or run **Copy chat as Markdown** from **Actions** for the whole conversation. In a thread, the worker's report has a copy icon and **Full worker conversation** has **Copy**.

## Where a thread starts

A thread starts from your files as they are now, uncommitted edits included. When your branch is behind its remote, it asks you first: **Update and start** or **Start anyway**. See [Where a Super-Agent thread starts](studio-thread-start.md).

## What each thread kind can do

`implement`, `fix` and `test` threads run commands and keep their changes. `investigate` threads run commands, such as tests or a network check, in a throwaway copy whose changes are discarded. `research` and `review` threads only read files and have no shell; asked to run commands, they say so. Hover a thread's kind for this. Every thread's sandbox keeps the thread network setting (off or package registries only), whatever the chat's access level.

## Bring a thread's work into your checkout

Without a GitHub remote, **Apply all** adds every finished thread to your files at once, after one check, with one **Undo**. With a GitHub remote, each thread opens a pull request. Folders without git work too. See [Land Super-Agent threads](studio-land-threads.md).

You can also ask the Super-Agent to do it, for example "commit my changes, then merge". It can also apply one thread (`apply_thread`) or several together (`apply_threads`), or pull your branch (`pull_branch`) when you ask. It has three git tools for your own checkout:

| Tool | What it does | Asks you first |
| --- | --- | --- |
| `git_status` | Reads your branch, staged, unstaged and untracked files, and recent commits. | No |
| `git_commit` | Commits on your current branch with your git identity and hooks. It commits what is staged, the files you name, or every change to tracked files. | Yes, every time |
| `git_unstage` | Unstages files; the changes stay in your files. | Yes, every time |

The Super-Agent uses them only when you ask in the chat, and it never stashes, resets or discards your changes.

To decide once what happens to finished threads, open **Thread settings** under the prompt box and pick under **When a thread is done**: **Ask me** (the default), **Apply as they finish**, **Merge into my branch**, or **Open a pull request**. You can also tell the Super-Agent, for example "always open a PR"; it saves the same choice. The choice is kept for the folder across Studio restarts. Set a default for all folders with `super_agent.on_thread_ready` in `agent-forge.toml`. The same panel sets what threads' sandboxes may reach: see [Builds and dependencies in Super-Agent threads](studio-thread-builds.md).

Workers can run read-only git commands such as `git status` and `git diff` in their sandbox. Studio commits their changes for them. Tool caches such as `__pycache__/`, `*.pyc`, `.pytest_cache/` and `node_modules/` are never committed, even without a `.gitignore`, so parallel threads do not conflict on them.

When you name a test or build command in the chat, for example "run mvn test in each thread", the Super-Agent passes it to those threads as their own check. The command runs in a clean copy when the worker finishes, and the card shows whether it passed. Other threads use the folder's check below.

A thread may delete files, run `git clean` or discard changes in its own worktree without asking, because your files change only when you merge its reviewed diff. This is the rule the **Auto** access level uses when checkpoints can undo a change. Force pushes, `git reset --hard` and branch deletions are still refused, also when chained after an allowed command.

When a worker reports a problem, such as a check it could not run with the network off, the card and the thread show its first sentence in an amber note, with **Show details** for the rest. The update at the end of the chat says how many workers reported one. A failed check is normally retried once, from the same change, with the check's output. When the worker reported a problem with its environment, the thread waits for you instead, because a retry would fail the same way at full cost.

**Thread settings** holds what all threads of the folder share: the check command, what happens when a thread is done, and the thread network. It opens from under the prompt box, from **Threads** in the top bar, from **Actions**, and wherever a report or a reply names it. One **Save** at the bottom keeps them all. A check command you save applies to threads already running, when they reach their check. When a check fails, the thread shows the end of its output under **Check output**. It also names the model threads use. The settings are kept for the folder. An empty check falls back to `super_agent.verify_command` from `agent-forge.toml`. A check command set for the folder wins over one the Super-Agent passes for a thread, and the Super-Agent is told so. With none at all, changes arrive marked **Committed, unchecked**.

**A check may run for 30 minutes**, so a project's first full build and tests can finish. The worker may run one command as long. Each check starts in a new sandbox without the worker's build output or downloads, because a worker could plant results there that make a bad change pass. A check stopped at the limit proves nothing: the thread keeps its commit, ends **Committed, unchecked**, and never merges or applies by itself. **Open PR** lets your CI judge it. To change the limit, set `check_timeout_seconds` under `[sandbox]` in `~/.agent-forge/config.toml`; the next run uses it ([ADR-066](../adr/066-checks-get-time-and-a-timeout-keeps-the-work.md)).

**A failed check keeps the thread's work** on its branch, but it cannot merge, apply or open a pull request ([ADR-069](../adr/069-a-failed-check-keeps-the-work.md)). **Check again** runs only the check on that commit, with no model call. **Try to fix**, or a message, sends the worker back to the same change with the check's output. **Cancel** deletes the branch. A thread that changes a [protected file](check-integrity.md) counts as failed too.

The Super-Agent cannot let a thread that waits for your approval run; only you can, with **Let it run**. A thread whose check failed was already allowed to run, so when you ask, the Super-Agent reruns its check (`rerun_check`) or sends it a message.

## Needs you

**Needs you** sits above the threads and lists every decision the Super-Agent waits on that no thread card asks. That covers work started outside Studio, for example with `agent-forge super run`, and a merged result that fails the whole check. Each card says what it is about, names the threads or tickets involved, and offers two answers. **Details** shows the end of the check output. The look follows the Studio design language drawn in Google Stitch (Google Labs): amber for a decision, red only for a failed check.

| Card | First choice | Second choice |
| --- | --- | --- |
| The merged result fails the whole check | **Fix in a thread**: a `fix` thread gets the failing output and reruns the same command as its own check | **Dismiss** |
| Work is ready to merge | **Merge all** | **Not now** |
| Two changes touch the same lines | **Try again** | **Drop it** |
| This would go over the budget | **Allow it** | **Cancel** |
| The Super-Agent is unsure what you meant | **Go ahead** | **Cancel** |
| Waiting for your approval, or its check failed | **Approve** or **Run again** | **Reject** or **Cancel** |

The result of work that came from a GitHub issue is listed too, once it is done or waits for a person. You read the comment, then post it on the issue or leave it out ([guide](../guide/super-agent.md#tell-an-issue-how-its-work-went)).

An approval, question, budget stop or finished work on a Studio thread stays on that thread's card (**Let it run**, **Merge**), so it is not listed twice. The count on the activity bar includes Needs you cards.

## Choose the model threads use

Threads run on the model in the **model chip** under the Super-Agent's message box. The Agent prompt shares that chip: picking a model in either one is remembered and used by both. **Let it run**, a message to a thread, and a retry use the model picked now, not the one an earlier run used.

## When a thread fails

A failed thread shows what went wrong and what to do, for example **The model's quota is used up**. Pick another model on the card and choose **Switch model and retry**, or **Retry** on the same model. Either starts a new thread with the same instructions. Studio does not retry a quota error on its own, because the same model fails again.

A thread can also stop at **agent-forge's own per-run limit**: tokens, steps, cost or time. This is not your provider account. A thread run gets `super_agent.thread_max_tokens` (default 1,600,000) and `super_agent.thread_max_iterations` (default 40). When a limit stops it, Studio commits the work so far on the thread's branch as a `wip:` commit, and the card offers:

- **Continue with more budget**: a new thread starts from that work, with a fresh budget, and is told to finish it.
- **Start over**: a new thread starts from your current branch and drops the stopped work.

Studio's local server also limits how many requests one client sends. A signed-in Studio gets 20 times the anonymous quota, so normal polling never reaches it. If it does, the banner says it is Studio's own limit.

## Studio recovers on its own

- **Session tokens:** when another tab renews the sign-in, an action that fails with a stale security token gets a new one and is sent once more.
- **Connection:** after the connection drops, Studio reconnects with growing waits, up to 30 seconds apart.
- **Updates:** when Studio is updated while a tab is open, a banner offers **Reload**.
- **Two programs, one folder:** the first one with a running thread holds the folder's threads. A second Studio or terminal shows them as running, and can act on them once they are done.
- **Older threads:** a thread that finished under an earlier Studio version, but lost its branch, comes back **Committed** with its diff, or **Merged** when the change is already in your branch.

## Swarms (experimental)

A swarm runs several threads on one goal under one cost and time cap: best-of-N attempts with a judge, or disjoint parts merged once. See [Super-Agent swarms](super-agent-swarms.md).

## How to test it

```bash
pytest tests/unit/test_studio_super_dispatch.py tests/unit/test_super_threads.py tests/unit/test_super_thread_batch.py tests/unit/test_super_inbox.py tests/unit/test_folder_lock.py -v
(cd apps/studio && npx vitest run src/__tests__/SuperAgentPanel.test.tsx src/__tests__/ThreadBatchBar.test.tsx src/__tests__/NeedsYou.test.tsx)
```

## Related

- [Land Super-Agent threads](studio-land-threads.md)
- [Super-Agent orchestration and declarative systems](super-agent-and-systems.md)
- [Super-Agent swarms](super-agent-swarms.md)
- [RFC-006: Super-Agent as a Session Supervisor](../rfcs/006-super-agent-session-supervisor.md)
