# Where a Super-Agent thread starts

Know which version of your code a [Super-Agent thread](studio-super-agent.md) works on, and update an old branch first (`available`).

## Your files as they are now

While finished threads wait for you (the default) or are applied as they finish, a thread starts from your files as they are now, uncommitted edits included. Earlier threads' work that you applied is in its copy.

- Studio records your files as a commit on top of `HEAD` with a temporary index. Your files, index and stash are not touched.
- **Review diff** and **Apply all** show and apply only the thread's own change.
- **Merge** and **Open PR** first move the thread's change onto your last commit, so they never carry your uncommitted edits. If the change needs those edits, Studio says so: apply it instead, or commit your edits and try again.
- With the **merge** or **pull_request** policy, threads land on their own, so they start from your last commit as before.
- Research and review threads read your folder directly.

## When your branch is behind

Before a thread that changes code starts, Agent Forge asks the branch's remote for newer commits. Threads started within a minute share one check.

```mermaid
flowchart TD
  T[New thread, or a finished one run again] --> Q{Remote has newer commits?}
  Q -->|no, or there is no remote| S[Starts]
  Q -->|cannot tell: offline, sign-in needed, no answer| N[Starts, with a note]
  Q -->|yes, and you have commits of your own| N
  Q -->|yes, a fast-forward is enough| W[Needs you]
  W -->|Update and start| U[Branch updated] --> S
  W -->|Start anyway| S
```

- **One answer covers every waiting thread.** After **Start anyway**, threads do not ask again until your branch or the remote changes.
- **Update and start** only fast-forwards. When your uncommitted edits are in the way, nothing changes and the message names the files.
- After an update, the worker is told to check first that its instructions still match the code.
- Research, review and investigate threads, and swarms, start without waiting.
- Turn the check off with `check_remote = false` under `[super_agent]`. The terminal has the same choice: `/threads update`, or `/threads <id> run`. `agent-forge super run` prints the notice and goes on.

[ADR-067](../adr/067-threads-ask-before-starting-on-an-old-branch.md) gives the reasons.

## How to test it

```bash
python -m pytest tests/unit/test_git_freshness.py tests/unit/test_thread_update_and_earlier.py
```

## Related

- [Super-Agent threads](studio-super-agent.md)
- [Land Super-Agent threads](studio-land-threads.md)
- [Git in Studio](studio-git.md)
