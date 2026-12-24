# ADR-067: Threads ask before they start on an old branch

- **Status:** Accepted
- **Date:** 2026-12-24
- **Deciders:** `@akoita`

## Context

A Super-Agent thread starts from the user's files. Git compares a branch only with the last fetch, so a branch can look up to date while its remote is many commits ahead. A thread then works on code that was already changed, and its pull request conflicts.

Running a finished thread again had a related problem. Stopping the new run left the thread cancelled, so the finished work of the earlier run could no longer be opened as a pull request.

## Decision

1. **Ask the remote before a thread that changes code starts.** `agent_forge/git_freshness.py` fetches only the followed branch, over plain git, for any host. Studio, terminal chat and `agent-forge super run` share it.
2. **Wait for the user only when a fast-forward would fix it.** One answer, update or start anyway, covers every waiting thread. The same two commits are never asked about twice.
3. **Everything else starts at once, with a note:** offline, sign-in needed, no answer in 20 seconds, or commits on both sides. The check must never block work.
4. **Never change the checkout without that answer.** Fetching changes only the remote-tracking branch. Updating is a fast-forward; it never stashes, merges or overwrites edits.
5. **The fetch runs nothing the repository chose.** It runs no hook and never prompts. When the repository's own settings name a program, such as an SSH command or a credential helper, the fetch is skipped with a note. The user's own global git settings still apply.
6. **A new run replaces finished work only when it finishes too.** Stopping it restores the earlier result. After a failure, the user can choose the earlier result.

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Update the branch without asking | The user's checkout would change under them. |
| Start threads from the remote branch instead | Threads would miss the user's own uncommitted work, which they start from today. |
| Only warn, and start anyway | The thread spends its budget on old code before the warning is read. |
| Fetch in the background all the time | Constant network use and sign-in failures, for a number that matters when work starts. |

## Consequences

- Starting a thread can take as long as one fetch, at most 20 seconds, once a minute per folder.
- Repositories that set their own credential helper or SSH command get a note instead of a check.
- Turn the check off with `super_agent.check_remote = false`.
