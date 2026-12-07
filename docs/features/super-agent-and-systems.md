# Super-Agent orchestration and declarative systems

Project-level Router–Worker ticket orchestration (`agent-forge super`) and declarative multi-agent topologies (`agent-forge system`) (`partial`).

## What it does

- **Super-Agent (`agent-forge super`):** Routes user requests via `IntakeRouter` and an admission matrix (`guarded`, `strict`, `auto`) into a persistent `TicketLedger`, dispatches parallel worktree workers, verifies candidates, and integrates passing branches (`--auto-integrate`).
- **No-change tickets:** When a worker returns an empty patch, the Super-Agent runs the verify command on the unchanged base revision. If it passes, the ticket is marked `integrated` with `verification_reason: already_satisfied`, because earlier work already did the job. Otherwise the ticket retries, then goes to the inbox. With no verify command, nothing can check the base, so the ticket ends at once as `integrated` with `verification_reason: no_change`; Studio shows it as **Nothing to change**.
- **No verify command:** When neither a verify command nor a verifier is set, a changed ticket goes straight to `ready_for_review` with `verification_reason: unverified`. It does not retry or wait in the inbox. Automatic and bulk integration skip it; you integrate it by name after you review the diff.
- **Studio Super-Agent chat:** A conversational supervisor that starts worker threads, follows them, steers or stops them. A finished thread merges into your branch on its own; its diff and conversation stay in the thread. See [Use it in Studio](#use-it-in-studio).
- **Declarative `system.yaml` (`agent_forge.systems`):** Validates `agent-forge.io/v1alpha1` multi-agent graphs (cycles, reachability, secrets, egress rules, budgets), computes topological execution stages, and runs local dry-run simulations.

## Where it runs

- **Available locally:** `agent-forge super`, `agent-forge system`, Studio Super-Agent chat (`/workspace/super/*`), Python `SystemBuilder` (`agent_forge.systems`), and TypeScript `SystemBuilder` (`apps/studio/src/sdk/systemSdk.ts`).
- **Planned:** Managed multi-tenant cloud control plane and observability/kill-switch Admin Console (Milestone 18 issues `#253`–`#254`).

## How to use it

```bash
# Super-Agent ticket intake and status
agent-forge super run --repo . --verify-command "python -m pytest -q" "Add input validation and tests"
agent-forge super status --repo .
agent-forge super integrate --repo .
agent-forge super integrate --repo . --ticket tkt-1234abcd   # also merges an unchecked ticket

# Declarative system.yaml validation, planning, and dry-run
agent-forge system validate examples/systems/multi-agent-coding.yaml
agent-forge system plan examples/systems/multi-agent-coding.yaml --output-format mermaid
agent-forge system run examples/systems/single-agent.yaml --goal "Fix health endpoint" --repo . --dry-run
```

## Use it in Studio

Open the Super-Agent from the activity bar on the left. It is a chat, like the Agent panel, and takes the Agent's place until you close it. Tell it what you want; it starts worker threads, follows them and reports back.

A **thread** is one ticket that a worker runs in its own git worktree. When the worker finishes, the check command runs and Studio commits the work on the thread's own branch, without asking. Landing that branch is a separate step: by default the thread waits as **Committed** until you choose **Merge** or **Open PR**.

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
2. Follow each thread on its card in the chat. The card shows the title, a live status, the step the worker is on and the elapsed time. When threads finish, an update at the end of the chat says what is committed, merged, or waits for you. The Super-Agent slot on the activity bar pulses while threads work and shows how many need you.
3. Open any thread at any time from its card, or from **All threads** above the chat. It opens as a tab beside the chat, so you can talk to the Super-Agent and to several threads in parallel. You see its live steps, the worker's report, the full conversation and its instructions. Close a tab with its **×**; **New chat** starts a fresh Super-Agent conversation, and threads keep running.
4. In a thread, use its own message box, marked **To this thread only**, to steer it. It is the same box as the Agent's, with `@` context and the model chip. A message to a running thread is applied when its current attempt ends; a message to a finished thread runs it again from a fresh copy with your note.
5. Use **Review diff** to see what a thread changed, before or after it merged. The diff survives the merge: Studio keeps the change under `refs/agent-forge/tickets/<id>/` before it deletes the thread's branch.
6. Use **Stop** on a running thread, or **Let it run** on one that waits for your approval.
7. To copy, hover a message and use its copy icon, or use **Copy chat** in the header for the whole conversation as Markdown. In a thread, the worker's report has a copy icon and **Full worker conversation** has **Copy**.

### Bring a thread's work into your checkout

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
- **Merge.** Studio never stashes or rewrites your uncommitted changes. When they would block a merge, because they overlap the thread's files or some are staged, **Merge** is disabled and the card says why under **Merge waits**. Apply still works.

### Folders that are not git repositories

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

To decide once what happens to finished threads, open the gear button and pick under **When a thread is done**: **Ask me** (the default), **Merge into my branch**, or **Open a pull request**. You can also tell the Super-Agent, for example "always open a PR"; it saves the same choice. The choice is kept for the folder across Studio restarts. Set a default for all folders with `super_agent.on_thread_ready` in `agent-forge.toml`.

Workers can run read-only git commands such as `git status` and `git diff` in their sandbox. Studio commits their changes for them. Tool caches such as `__pycache__/`, `*.pyc`, `.pytest_cache/` and `node_modules/` are never committed, even without a `.gitignore`, so parallel threads do not conflict on them.

The gear button holds the settings: the check command and what happens when a thread is done. It also names the model threads use. The settings are kept for the folder. An empty check falls back to `super_agent.verify_command` from `agent-forge.toml`; with neither, changes arrive marked **Committed, unchecked**.

The Super-Agent cannot let a thread that waits for your approval run; only you can, with **Let it run**.

### Choose the model threads use

Threads run on the model in the **model chip** under the Super-Agent's message box. The Agent prompt shares that chip: picking a model in either one is remembered and used by both. **Let it run**, a message to a thread, and a retry use the model picked now, not the one an earlier run used.

### When a thread fails

A failed thread shows what went wrong and what to do, for example **The model's quota is used up**. Pick another model on the card and choose **Switch model and retry**, or **Retry** on the same model. Either starts a new thread with the same instructions. Studio does not retry a quota error on its own, because the same model fails again.

A thread can also stop at **agent-forge's own per-run limit**: tokens, steps, cost or time. This is not your provider account. A thread run gets `super_agent.thread_max_tokens` (default 500,000) and `super_agent.thread_max_iterations` (default 40). When a limit stops it, Studio commits the work so far on the thread's branch as a `wip:` commit, and the card offers:

- **Continue with more budget**: a new thread starts from that work, with a fresh budget, and is told to finish it.
- **Start over**: a new thread starts from your current branch and drops the stopped work.

Studio's local server also limits how many requests one client sends. A signed-in Studio gets 20 times the anonymous quota, so normal polling never reaches it. If it does, the banner says it is Studio's own limit.

### Studio recovers on its own

- **Session tokens:** when another tab renews the sign-in, an action that fails with a stale security token gets a new one and is sent once more.
- **Connection:** after the connection drops, Studio reconnects with growing waits, up to 30 seconds apart.
- **Updates:** when Studio is updated while a tab is open, a banner offers **Reload**.
- **Older threads:** a thread that finished under an earlier Studio version, but lost its branch, comes back **Committed** with its diff, or **Merged** when the change is already in your branch.

### Swarms (experimental)

A swarm runs several threads on one goal and keeps one result ([RFC-007](../rfcs/007-agent-swarms.md)). Swarms are off by default; turn them on with `super_agent.swarms_enabled = true` in `agent-forge.toml`.

With swarms on, the Super-Agent gets five more tools. Only the `best_of_n` pattern can be started today.

| Tool | What it does | Asks you first |
| --- | --- | --- |
| `start_swarm` | Starts a swarm from a plan: title, goal, pattern, and `count` with shared `instructions` or a `members` list | Yes. The card shows the members, models, estimated cost and the hard caps |
| `wait_for_swarm` | Waits until the members finish or a cap stops the swarm, then returns one digest | No |
| `read_swarm` | Reads one swarm with its candidates, or lists all swarms | No |
| `cancel_swarm` | Stops the members and removes their branches | No |
| `integrate_swarm` | Merges the member you chose and discards the others | Yes, always, even with `approval_mode = "auto"` |

The estimate assumes each member uses up to `super_agent.default_ticket_max_tokens`, with a tenth of them as output, priced at the member's model rate. If a model has no known price, the card says the cost is unknown. The cost cap (`swarm_default_max_cost_usd`, $1 by default) stops the swarm whatever the estimate says.

#### The judge

When a best-of-N swarm finishes, a judge recommends one ready member ([#395](https://github.com/akoita/agent-forge/issues/395)). It compares members two at a time and the winner of each pair goes on. Each pair gets `swarm_judge_votes` votes (3 by default), with the two members swapped on alternate votes so the order cannot decide.

```mermaid
flowchart LR
  ready["Ready members"] --> passed{"Any passed<br/>their check?"}
  passed -- yes --> field["Only those compete"]
  passed -- no --> all["All ready members compete"]
  field --> pairs["Pairs: N votes each,<br/>order swapped"]
  all --> pairs
  pairs --> pick["Judge's pick +<br/>confidence"]
  pick --> mode{"select"}
  mode -- "judge_then_user" --> user["You choose"]
  mode -- "auto, confident" --> chosen["Judge chooses"]
  mode -- "auto, unsure" --> user
  user --> merge["Merge needs your approval"]
  chosen --> merge
```

- **What the judge reads:** per member, the check result, change size, the worker's note and the diff (cut at 12,000 characters). Never the transcript.
- **Who answers:** each vote goes through the RFC-006 `DecisionPolicy`. A decision model (`super_agent.decision_model`, `typesafe/jev-1.14` by default) answers when `OPENROUTER_API_KEY` is set. The configured LLM answers otherwise, when the decision model fails, or when its confidence is under `decision_min_confidence`. The configured LLM is the model last picked in Studio, else `agent.default_model`.
- **Confidence:** the winner's weakest pairwise score. A tie, or a pair with no answered vote, goes to the member that passed its check, then the smaller change, then the earlier member.
- **No judge:** without any key, the record says why and you choose as before.

`select` is part of the swarm plan. `judge_then_user` (default) shows the judge's pick and you choose. `user` skips the judge. `auto` lets the judge choose alone when its confidence reaches `min_confidence` (`swarm_auto_min_confidence`, 0.8 by default); below that, you choose. Merging always asks you.

Every judgment is kept with the swarm next to your final pick. `GET /workspace/super/swarms/selection-log` exports one row per judged swarm with `judge_pick`, `final_pick` and `agreed`, so you can measure the judge before trusting `auto`.

The Super-Agent reports the judge's pick but never chooses a member on its own unless the plan says `select: auto`. The member that gets merged is the one named on the approval card you accept.

In Studio, a started swarm shows as one card in the Super-Agent chat. It lists every member with its model, status, tokens and cost, under a bar of the swarm's cost against its cap. **Compare** opens the ready members side by side: check result, change size, the worker's note, the patch, and a **Judge's pick** badge with its confidence and reason. Choose one, then **Merge**; Studio discards the others. **Stop swarm** cancels it at any point. The command palette's **Show swarms** opens the newest swarm, and the **Swarms** row above the chat lists them all.

| Swarm HTTP route | Purpose |
| --- | --- |
| `GET /workspace/super/swarms` | Every swarm of the folder, and whether swarms are on |
| `GET /workspace/super/swarms/{id}` | One swarm, with its candidates once it is selecting or ready |
| `POST /workspace/super/swarms/{id}/select` | Choose a member (`{"thread_id": "tkt-..."}`) |
| `POST /workspace/super/swarms/{id}/judge` | Ask the judge again |
| `GET /workspace/super/swarms/selection-log` | The judge's pick next to the final pick, one row per judged swarm |
| `POST /workspace/super/swarms/{id}/integrate` | Merge the chosen member and discard the others |
| `POST /workspace/super/swarms/{id}/cancel` | Stop the swarm |

## How to test it

```bash
pytest tests/unit/test_super_agent.py tests/unit/test_super_agent_dispatcher.py tests/unit/test_super_agent_surfaces.py tests/unit/test_studio_super_dispatch.py tests/unit/test_super_threads.py tests/unit/test_super_swarms.py tests/unit/test_swarm_judge.py tests/unit/test_decisions.py tests/unit/test_system_spec.py tests/eval/test_super_agent_eval.py -v
(cd apps/studio && npx vitest run src/__tests__/SuperAgentPanel.test.tsx src/__tests__/SwarmCard.test.tsx && npx playwright test e2e/swarms.spec.ts)
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| Super-Agent CLI | `agent-forge super route \| status \| inbox \| resolve \| integrate` | Ticket ledger and worktree worker dispatch |
| Systems CLI | `agent-forge system validate \| plan \| run` | Validate, plan, and dry-run `system.yaml` |
| Studio supervisor session | ACP `session/new` with `_meta.agentForge.role: "supervisor"` | Super-Agent chat with thread tools, plus swarm tools when `super_agent.swarms_enabled` is on |
| Threads HTTP API | `GET /workspace/super/threads`, `GET /workspace/super/threads/{id}`, `POST /workspace/super/threads/{id}/message \| approve \| cancel \| retry \| integrate \| pull-request`, `POST /workspace/super/threads/settings` | Studio thread list and thread view |
| Ticket HTTP API | `GET /workspace/super/state`, `GET /workspace/super/ticket/{id}/diff`, `POST /workspace/super/route \| dispatch \| inbox/resolve \| integrate`, `POST /workspace/super/ticket/{id}/cancel` | Ticket ledger access and diff review |

## Limits

- Status is `partial`: local Super-Agent orchestration and `system.yaml` validation and planning are shipped and tested deterministically. Live-model evidence is one two-ticket smoke run on Claude Haiku 5.5 and Sonnet 5.5 (2026-11-30); there is no benchmark yet. See [status](../status.md).
- `agent-forge system run` and every control-plane dispatch (`agent-forge deploy run`, `#253`) run the stub simulator unless a real worker and check are supplied. Reports say `outcome: simulated` and never claim verification. Real control-plane execution is planned in Milestone 22; the Admin Console (`#254`) is paused.

## Related

- [System spec (`system.yaml`)](../system-spec.md)
- [ADR-031: Multi-Agent Cloud Platform & Super-Agent](../adr/031-multi-agent-cloud-platform-and-super-agent.md)
- [RFC-005: Super-Agent Project Orchestration](../rfcs/005-super-agent-project-orchestration.md)
- [RFC-006: Super-Agent as a Session Supervisor](../rfcs/006-super-agent-session-supervisor.md) (accepted, first slice implemented)
- [RFC-007: Agent Swarms in the Super-Agent](../rfcs/007-agent-swarms.md) (accepted, [ADR-035](../adr/035-agent-swarms-pattern-runtime.md); runtime, best-of-N, the judge, supervisor tools and the Studio swarm card, behind `super_agent.swarms_enabled`)
- [Roadmap](../roadmap.md)
