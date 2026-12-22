# Super-Agent in Studio

The Super-Agent takes a message in Studio's chat, splits your goal into worker threads, runs each in its own git worktree and reports back. This page covers using it in Studio; the [Super-Agent and systems](super-agent-and-systems.md) page covers the CLI, `system.yaml` and limits.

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

A **thread** is one ticket that a worker runs in its own git worktree. When the worker finishes, the check command runs and Studio commits the work on the thread's own branch, without asking. Landing that branch is a separate step: by default the thread waits as **Committed** until you choose **Merge** or **Open PR**. Research, review and investigate threads change nothing, so they end **Answered**, with no Merge or Apply.

```mermaid
flowchart LR
  U[You ask in the chat] --> S[Super-Agent]
  S -->|start_thread| W[Working]
  W --> C[Checking]
  C -->|check passes or none set| R[Committed on its branch]
  C -->|check fails| N[Needs you]
  N -->|Let it run or a message| W
  R -->|Merge, or policy merge| M[Merged]
  R -->|Open PR, or policy pull_request| P[Pull request open]
  M -->|Review diff any time| M
```

1. Ask for a change, for example `Add subtract() to calc.py with a test, and a multiply() too`. The Super-Agent starts one thread per independent change.
   Each thread reserves its token budget (`super_agent.thread_max_tokens`) while it may run, out of the folder's total (`super_agent.max_total_tokens`). A thread that does not fit shows **Queued** and starts on its own when a running thread ends; **Let it run** starts it at once.
2. Follow each thread on its card in the chat. The card shows the title, a live status, the step the worker is on and the elapsed time. When threads finish, an update at the end of the chat says what is committed, merged, or waits for you. Threads that an earlier chat started stay out of it: one line says how many of them need you, wait to be merged or failed, and **Show them** opens their cards. The **Chat** button on the activity bar pulses while threads work and shows how many need you.
3. Open any thread at any time from its card, or from **Threads** in the top bar, which also shows live status counts. It opens as a tab beside the chat, so you can talk to the Super-Agent and to several threads in parallel. Drag the divider between the chat and the thread to resize them; double-click it to reset. Studio remembers the width for each folder. You see its live steps, the worker's report, the full conversation and its instructions. Close a tab with its **×**; **New** starts a fresh conversation, and threads keep running.
4. In a thread, use its own message box, marked **To this thread only**, to steer it. It is the same box as the Agent's, with `@` context and the model chip. A message to a running thread is applied when its current attempt ends. A message to a finished thread, even one already applied or merged, runs that same thread again from your current files with your note, so follow-ups on one subject stay in one thread. A failed or cancelled thread continues in a new thread.
5. Use **Review diff** to see what a thread changed, before or after it merged. The diff survives the merge: Studio keeps the change under `refs/agent-forge/tickets/<id>/` before it deletes the thread's branch.

   Studio deletes a thread's local branch once nothing on it is left to land: after **Merge**, after **Apply to my files** of the whole change, and once its pull request merges on GitHub. A message that re-runs a finished thread deletes the earlier run's branch only when the re-run commits its own; a re-run that fails keeps it. Only branches under `super_agent.worktree_branch_prefix` (default `agent-forge/super`) are touched, and remote branches never.
6. Use **Stop** on a running thread, or **Let it run** on one that waits for your approval.
7. To copy, hover a message and use its copy icon, or run **Copy chat as Markdown** from **Actions** for the whole conversation. In a thread, the worker's report has a copy icon and **Full worker conversation** has **Copy**.

## Where a thread starts

While finished threads wait for you (the default **ask** policy), a thread starts from your files as they are now, uncommitted edits included. Earlier threads' work that you applied is in its copy, so it never works from stale code.

- Studio records your files as a commit on top of `HEAD` with a temporary index. Your files, index and stash are not touched.
- **Review diff** and **Apply to my files** show and apply only the thread's own change.
- **Merge** and **Open PR** first move the thread's change onto your last commit, so they never carry your uncommitted edits. If the change needs those edits, Studio says so: apply it instead, or commit your edits and try again.
- With the **merge** or **pull_request** policy, threads land on their own, so they start from your last commit as before.
- Research and review threads read your folder directly.

## What each thread kind can do

`implement`, `fix` and `test` threads run commands and keep their changes. `investigate` threads run commands, such as tests or a network check, in a throwaway copy whose changes are discarded. `research` and `review` threads only read files and have no shell; asked to run commands, they say so. Hover a thread's kind for this. Every thread's sandbox keeps the thread network setting (off or package registries only), whatever the chat's access level.

## Bring a thread's work into your checkout

A committed thread lands in one of three ways. Studio picks the first button for your folder:

| Button | What it does | Your checkout | First when |
| --- | --- | --- | --- |
| **Open PR** | Pushes the branch to `origin` and opens a GitHub pull request into your current branch. Needs a GitHub token (`GITHUB_TOKEN`, `GH_TOKEN`, or `agent-forge auth login github`). | Not touched until you **Pull**. | `origin` is on GitHub |
| **Apply to my files** | Adds the change to your files as uncommitted edits, merged line by line with your own edits. | Changed files are updated; nothing is staged or committed. | No GitHub remote |
| **Merge** | Merges the branch into your current branch with `git merge`. | Files the thread changed are updated; your other edits stay. | Never first; always offered in a git folder |

```mermaid
flowchart LR
  C[Committed on its branch] -->|Open PR| P[Pull request on GitHub]
  P -->|merged on GitHub| L[Card offers Pull]
  L -->|Pull: fast-forward only| B[In your branch]
  C -->|Apply to my files| A[Uncommitted edits in your files]
  A -->|you review and commit| B
  C -->|Merge| B
```

- **Pull request, the usual way.** Studio checks open pull requests on GitHub about once a minute. When one merges there, the card says so and offers **Pull**. Pull fast-forwards your branch from `origin`. It refuses, with the reason, when your branch has its own commits or your uncommitted edits touch the same files.
- **Apply.** Apply writes nothing unless every file merges cleanly. When your edits change the same lines as the thread, the card names the files and nothing changes. Your staged changes stay staged. In **Review diff**, **Apply to my file** applies one file the same way.
- **When lines clash.** The card offers two ways forward:
  - **Resolve with the thread** runs the thread again from its own work, with your current version of each clashing file merged in and conflict markers where lines clash. The thread resolves them in its worktree and commits. Your files and index are not touched. When the thread is ready again, **Apply to my files** merges cleanly.
  - **Apply with conflict markers** writes the change into your files, with `<<<<<<< your files` and `>>>>>>> thread` markers around the clashing lines. Fix them, then commit. A file that one side added or removed still blocks this; resolve it with the thread instead.
- **Merge.** Studio never stashes or rewrites your uncommitted changes. When they would block a merge, because they overlap the thread's files or some are staged, **Merge** is disabled and the card says why under **Merge waits**. Apply still works. When the overlapping files match the thread's copy exactly, the thread started from those uncommitted edits: commit them and the merge brings in only the thread's own work.

## Folders that are not git repositories

Threads also run in a plain folder. Studio keeps a private git copy of the folder under `~/.agent-forge/folder-copies/`, never inside it, and refreshes the copy each time a thread starts. Heavy or generated directories such as `node_modules/`, `.venv/` and `__pycache__/` are not copied, and folders with more than 20,000 files are refused.

- Bring a thread's work in with **Apply to my files**. **Merge** and **Open PR** are hidden, because there is no branch or remote.
- The **Merge into my branch** policy applies finished threads to the folder instead. **Open a pull request** waits for you.
- **Make it a git repository**, at the top of the Super-Agent, runs `git init` and commits the folder's files, with the heavy directories listed in `.git/info/exclude`. Afterwards Merge and pull requests work. Apply or finish the threads started on the private copy first; they stay with the copy.

You can also ask the Super-Agent to do it, for example "commit my changes, then merge". It can also apply a thread (`apply_thread`) or pull your branch (`pull_branch`) when you ask. It has three git tools for your own checkout:

| Tool | What it does | Asks you first |
| --- | --- | --- |
| `git_status` | Reads your branch, staged, unstaged and untracked files, and recent commits. | No |
| `git_commit` | Commits on your current branch with your git identity and hooks. It commits what is staged, the files you name, or every change to tracked files. | Yes, every time |
| `git_unstage` | Unstages files; the changes stay in your files. | Yes, every time |

The Super-Agent uses them only when you ask in the chat, and it never stashes, resets or discards your changes.

To decide once what happens to finished threads, open **Threads → Thread settings** in the top bar and pick under **When a thread is done**: **Ask me** (the default), **Merge into my branch**, or **Open a pull request**. You can also tell the Super-Agent, for example "always open a PR"; it saves the same choice. The choice is kept for the folder across Studio restarts. Set a default for all folders with `super_agent.on_thread_ready` in `agent-forge.toml`. The same panel sets what threads' sandboxes may reach: see [Builds and dependencies in Super-Agent threads](studio-thread-builds.md).

Workers can run read-only git commands such as `git status` and `git diff` in their sandbox. Studio commits their changes for them. Tool caches such as `__pycache__/`, `*.pyc`, `.pytest_cache/` and `node_modules/` are never committed, even without a `.gitignore`, so parallel threads do not conflict on them.

When you name a test or build command in the chat, for example "run mvn test in each thread", the Super-Agent passes it to those threads as their own check. The command runs in a clean copy when the worker finishes, and the card shows whether it passed. Other threads use the folder's check below.

A thread may delete files, run `git clean` or discard changes in its own worktree without asking, because your files change only when you merge its reviewed diff. This is the rule the **Auto** access level uses when checkpoints can undo a change. Force pushes, `git reset --hard` and branch deletions are still refused, also when chained after an allowed command.

When a worker reports a problem, such as a check it could not run with the network off, the card and the thread show its first sentence in an amber note, with **Show details** for the rest. The update at the end of the chat says how many workers reported one. A failed check is normally retried once with the check's output. When the worker reported a problem with its environment, the thread waits for you instead, because a retry would fail the same way at full cost.

**Threads → Thread settings** in the top bar holds the settings: the check command and what happens when a thread is done. A check command you save applies to threads already running, when they reach their check. When a check fails, the thread shows the end of its output under **Check output**. It also names the model threads use. The settings are kept for the folder. An empty check falls back to `super_agent.verify_command` from `agent-forge.toml`. A check command set for the folder wins over one the Super-Agent passes for a thread, and the Super-Agent is told so. With none at all, changes arrive marked **Committed, unchecked**.

The Super-Agent cannot let a thread that waits for your approval run; only you can, with **Let it run**.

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
- **Older threads:** a thread that finished under an earlier Studio version, but lost its branch, comes back **Committed** with its diff, or **Merged** when the change is already in your branch.

## Swarms (experimental)

A swarm runs several threads on one goal under one cost and time cap: best-of-N attempts with a judge, or disjoint parts merged once. See [Super-Agent swarms](super-agent-swarms.md).

## How to test it

```bash
pytest tests/unit/test_studio_super_dispatch.py tests/unit/test_super_threads.py tests/unit/test_super_inbox.py -v
(cd apps/studio && npx vitest run src/__tests__/SuperAgentPanel.test.tsx src/__tests__/NeedsYou.test.tsx)
```

## Related

- [Super-Agent orchestration and declarative systems](super-agent-and-systems.md)
- [Super-Agent swarms](super-agent-swarms.md)
- [RFC-006: Super-Agent as a Session Supervisor](../rfcs/006-super-agent-session-supervisor.md)
