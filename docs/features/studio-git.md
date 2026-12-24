# Git in Studio

See the open folder's branch, what is not pushed or pulled, and what is not committed, then jump to the repository's host (`available`).

## What it does

When the open folder is inside a git repository, the top bar shows a branch chip:

- the branch name, or the commit when `HEAD` is detached;
- `↑n` commits to push and `↓n` commits to pull;
- an orange dot when there are uncommitted changes.

Click the chip to open the repository card:

| Section | Shows |
| --- | --- |
| Sync | Commits to push and pull, checked with the remote when the card opens, or why there is no upstream: not pushed yet, deleted on the remote, detached, or no commits yet. |
| Uncommitted changes | Counts of staged, changed, new and conflicted files, and the first six. Click a file to open it. |
| Last commit | Short hash, subject and age. The hash links to the commit on the host. |
| Merged with Agent Forge | How many changes made here are on the main branch, and [which ones](merged-changes.md). |
| Remote | The host (GitHub, GitLab, Bitbucket, another host, or a folder on disk) and links to the repository, the branch, its pull requests, and a new pull request. |

**Update <branch>** appears when the remote has commits that the branch lacks. It fast-forwards the branch and never overwrites uncommitted changes. When both sides have new commits, the card says to run `git pull` and choose merge or rebase.

Folders that are not git repositories show no chip.

## Where it runs

```mermaid
flowchart LR
    S[Studio top bar] -->|GET /workspace/git/status| B[Bridge]
    S -->|POST /workspace/git/check, card opens| B
    B -->|git status, git log -1, git config| G[(Repository)]
    B -->|git fetch, this branch only| R[(Remote)]
    B -->|branch, ahead/behind, head, remote + links| S
```

- `WorkspaceBridge.git_status` in `agent_forge/acp/workspace.py` runs git on the host. `agent_forge/acp/git_repo.py` parses the output and builds the host links.
- `check_branch` in `agent_forge/git_freshness.py` fetches the branch's upstream. It never asks for a password, runs no hook, and stops after 20 seconds. A failure becomes a note on the card, such as being offline or needing to sign in.
- It does not fetch when the repository's own settings name a program to run, such as an SSH command or a credential helper. Run `git fetch` yourself in that case.
- Remote URLs lose any user name or token before they leave the bridge.
- Studio refreshes the status on file changes, every 15 seconds while the tab is visible, when the window regains focus, and when the card opens. The file watcher skips `.git`, so commits and checkouts made in a terminal show up on the next poll.

## How to use it

1. Open a folder that is a git clone.
2. Read the chip in the top bar. Click it for the card.
3. Use **New pull request** to open the host's compare page for the branch.

Branch, pull request and commit links appear for GitHub, GitLab and Bitbucket remotes, and only once the branch has an upstream. Studio links to the upstream branch name, which can differ from the local one. For other hosts it shows only a repository link, guessed from the remote URL.

## How to test it

```bash
python -m pytest tests/unit/test_git_repo.py
(cd apps/studio && npx vitest run src/__tests__/GitRepoChip.test.tsx)
```

## Limits

- Between two openings of the card, ahead and behind counts are as of the last fetch. Studio does not fetch in the background; a new Super-Agent thread also [checks the remote](studio-thread-start.md#when-your-branch-is-behind).
- Studio does not read pull request state from the host, so it links to the pull request list instead of showing a status.
- The card can only update the branch: no branch switching, committing or pushing from it.

## Next phases

These are proposals, not built yet:

1. **Live pull request state.** The branch's open pull request with its checks, using the GitHub token Studio already uses for thread pull requests.
2. **Branch actions.** Switch or create a branch from the chip, with a warning when uncommitted changes would carry over.
3. **History and working-tree diff.** Recent commits on the branch, and a review view of uncommitted changes using `GET /workspace/git/diff`.

## Related

- [Changes that were merged](merged-changes.md)
- [Studio layout, themes and activity bar](studio-layout.md)
- [Working with the agent in Studio](studio-agent-workflow.md)
- [Super-Agent and systems](super-agent-and-systems.md)
