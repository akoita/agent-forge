# Changes that were merged

See how many changes made with Agent Forge reached a project's main branch, and which ones (`available`).

## How to use it

```bash
agent-forge merged --repo .
```

```text
2 changes made with Agent Forge are on main:
  2026-12-24  b5e26f3  thread  Fix the date filter
  2026-12-22  90c1d2e  chat    Add version
```

Each line shows the day the change reached main, the commit that brought it, who made it and its title. `--output-format json` prints the same data for a script.

In Studio, click the branch name in the top bar. **Merged with Agent Forge** shows the same count and list.

## What counts

- **One Super-Agent thread is one change.** A split swarm is one change, not one per part.
- **A chat's work counts per landing.** Turns that reached main in the same commit are one change.
- **It counts when it is on main**, never before. Main is the branch that `origin/HEAD` names, else `main`, else `master`. The local branch and its remote-tracking copy both count.
- **It counts once**, also when a chat turn applied a thread's work.

## How a change is recognized

```mermaid
flowchart TD
  C[A thread or a chat turn changed files] --> R{Its recorded commit is part of main?}
  R -->|yes| M[Counted, dated when main got it]
  R -->|no, or none recorded| L{Later commits on main hold at least 80% of its lines?}
  L -->|yes| M
  L -->|no| N[Not counted]
```

- Lines are compared per file, without outer spaces. Lines without a letter or digit prove nothing and are ignored. A change of fewer than five lines needs all of them.
- Only commits made after the change began are read, so older code with the same lines is not proof.
- A thread is compared by lines only when you landed it or it has a pull request that was not closed.
- Turns that you undid or rewound are left out.

## Where the data comes from

`merged_changes` in `agent_forge/merged_changes.py` reads the thread ledger, the sessions, their [checkpoints](studio-rewind.md) and the repository. Nothing is sent, and the remote is not asked.

Changes made before this feature count when their data is still there. Checkpoints are deleted after 14 days, so Agent Forge counts just before it deletes them. It keeps ids, commits and dates in the checkpoint store, not titles or code.

## How to test it

```bash
python -m pytest tests/unit/test_merged_changes.py
(cd apps/studio && npx vitest run src/__tests__/GitRepoChip.test.tsx)
```

## Limits

- A pull request merged on the host counts after `git fetch`. Until then, the list says how many wait for a pull.
- A change that you mostly rewrote before committing is not counted.
- If you reject a chat change without undoing it, then type the same lines yourself, it counts.
- A chat change that reaches main more than 14 days after it was made is not recognized, because its checkpoints are gone. Threads have no such limit.
- `agent-forge run` results are not counted, because it does not record where you apply them.
- Files that checkpoints skip, such as ignored files and files over 10 MB, and binary files are not compared.
- When Studio runs with its own `--sessions-dir`, its card counts threads but not chats. Pass the same folder to `agent-forge merged --sessions-dir`.
- Reading main stops after 45 seconds, and the list then says that some may be missing.

## Related

- [Git in Studio](studio-git.md)
- [Land Super-Agent threads](studio-land-threads.md)
