# ADR-060: Finished threads are applied together, checked once and undone once

- **Status:** Accepted
- **Date:** 2026-12-22
- **Deciders:** `@akoita`
- **Builds on:** [ADR-058](058-one-chat-with-a-role-per-turn.md)

## Context

In a folder with no GitHub remote, every finished Super-Agent thread needed its own click. Each thread had passed its check alone, but nothing checked them together. Folders without git also run threads, on a private git copy, and had the same problem.

## Decision

1. **One action applies them all.** Studio combines the finished threads with the user's files in a private copy, oldest first. The check command runs once on the result. Then the files are written all at once, as uncommitted edits.
2. **Nothing is written on doubt.** A failed check, a check that cannot run, or a file edited meanwhile leaves the folder as it was. Only the user can choose **Apply anyway**.
3. **A clash removes one thread, not the batch.** That thread merges the current files in its own worktree, resolves the clash and waits to be applied again.
4. **One undo per batch.** Studio keeps the trees before and after under `refs/agent-forge/batch/`. Undo is a reverse three-way merge, so later edits stay. It ends at the next commit, where git takes over.
5. **Automatic apply is the user's folder setting,** off by default. It takes only threads that passed their check. The Super-Agent cannot turn it on, and `agent-forge.toml` cannot set it, so a cloned project cannot either.
6. **Folders without git keep the private copy.** Threads always work in git worktrees, and applying works the same way everywhere.

## Alternatives

| Option | Why not |
| --- | --- |
| Apply automatically by default | Files would change under the user while they work. |
| Merge every branch with git | It needs a clean checkout or a stash, and Studio never stashes user work. |
| Require a git repository | It blocks parallel threads in a plain folder for no safety gain. |
| Copy the folder for each thread | It costs disk and loses the common base that three-way merges need. |

## Security basis

Applying changes the user's files, so it keeps the rule of ADR-058, which follows [OWASP LLM01](https://genai.owasp.org/llm2026/llm012026-prompt-injection/): explicit confirmation before privileged actions. **Apply all** is a click in Studio. When the Super-Agent does it in a chat the Agent also used, the user approves once, and the prompt names every thread. The combined check runs in the same sandbox and network setting as the threads.

## Consequences

- A batch is checked as a whole, so two changes that pass alone but fail together are caught before they reach the folder.
- A slow check makes the batch wait. It runs in the background and Studio shows the step.
- Only the last batch can be undone.
