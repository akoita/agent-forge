# Land Super-Agent threads

Bring the work of finished [Super-Agent threads](studio-super-agent.md) into your files or your branch, in any folder.

## What it does

A ready thread lands in one of three ways. Studio picks the first button for your folder:

| Button | What it does | Your checkout | First when |
| --- | --- | --- | --- |
| **Open PR** | Pushes the branch to `origin` and opens a GitHub pull request into your current branch. Without a [GitHub sign-in](#sign-in-to-github), it asks for one first. | Not touched until you **Pull**. | `origin` is on GitHub |
| **Apply all** | Adds every finished thread to your files as uncommitted edits, merged line by line with your own edits. | Changed files are updated; nothing is staged or committed. | No GitHub remote |
| **Merge** | Merges the branch into your current branch with `git merge`. | Files the thread changed are updated; your other edits stay. | Never first; always offered in a git folder |

```mermaid
flowchart LR
  C[Ready on its branch] -->|Open PR| P[Pull request on GitHub]
  P -->|merged on GitHub| L[Card offers Pull]
  L -->|Pull: fast-forward only| B[In your branch]
  C -->|Apply all| A[Uncommitted edits in your files]
  A -->|you review and commit| B
  C -->|Merge| B
```

## Apply all

Without a GitHub remote, one line under the threads says how many finished and how many passed their check. Choose **Review** to read the changes, then **Apply all**.

```mermaid
flowchart TD
  A[Apply all] --> B[Combine the threads and your edits in a private copy]
  B --> C{Check command passes?}
  C -->|no| N[Your files stay as they were. Read the output, or Apply anyway]
  C -->|yes, or none is set| W[Your files get the changes, uncommitted]
  B -->|lines clash| R[That thread resolves it in its own worktree]
  R -->|finished| O[1 thread waits to be applied]
  W --> U[Undo takes the whole batch back]
```

- **Check.** The folder's check command runs once, on the combined result, in a sandbox. Without a folder check, the threads' own check commands run instead. If you edit one of the same files meanwhile, nothing is written and Studio asks you to apply again.
- **See changes.** It opens the diffs of the applied threads, beside **Undo**.
- **Undo.** It keeps edits you made since. When they touch the same lines, nothing is undone. It works for the last batch, until you commit.
- **One thread only.** Open the **…** menu on its card and choose **Apply only this thread** or **Merge with git**.
- **Apply as they finish.** Turn it on under **Threads → Thread settings**. Only threads that passed their check are applied; the others wait. It is off by default, and the Super-Agent cannot turn it on. A thread that keeps clashing waits for you after two tries.

Threads start by themselves but your files change only on your click, or by that setting. [ADR-060](../adr/060-apply-finished-threads-together.md) gives the reasons.

## Pull requests, clashes and merges

- **Pull request, the usual way.** Studio checks open pull requests on GitHub about once a minute. When one merges there, the card says so and offers **Pull**. Pull fast-forwards your branch from `origin`. It refuses, with the reason, when your branch has its own commits or your uncommitted edits touch the same files.
- **Applying one thread.** It writes nothing unless every file merges cleanly. When your edits change the same lines as the thread, the card names the files and nothing changes. Your staged changes stay staged. In **Review diff**, **Apply this file** applies one file the same way.
- **When lines clash.** The card offers two ways forward:
  - **Resolve with the thread** runs the thread again from its own work, with your current version of each clashing file merged in and conflict markers where lines clash. The thread resolves them in its worktree and commits. Your files and index are not touched. When the thread is ready again, applying it merges cleanly.
  - **Apply with conflict markers** writes the change into your files, with `<<<<<<< your files` and `>>>>>>> thread` markers around the clashing lines. Fix them, then commit. A file that one side added or removed still blocks this; resolve it with the thread instead.
- **Merge.** Studio never stashes or rewrites your uncommitted changes. When they would block a merge, because they overlap the thread's files or some are staged, **Merge with git** is disabled in the card's menu, with the reason. Apply still works. When the overlapping files match the thread's copy exactly, the thread started from those uncommitted edits: commit them and the merge brings in only the thread's own work.

## What the pull request says

**Open PR** shows the title and the description first. You can change both. In the terminal, `/threads <id> pr` shows them and asks. Nothing is pushed before your yes.

| Part | Where it comes from |
| --- | --- |
| Title | The thread's name |
| **Check** | What Agent Forge recorded when it ran the check itself. Work that was not checked says so |
| **What changed** | The worker's last report: what changed, why, how it checked it, what it skipped |
| **Problems the agent reported** | Only when there are some |

The worker has read files that others may have written, so its report counts as untrusted text:

- Private details, such as home folders and secrets, are removed.
- It cannot notify people, close issues, load pictures or hide text on GitHub.

What you wrote is kept if the sign-in or GitHub fails: choose **Open PR** again. With **When a thread is done** set to open a pull request, or when you ask the Super-Agent for one, the same text is posted without this step.

## Sign in to GitHub

**Open PR** uses the first of these it finds: `GITHUB_TOKEN`, `GH_TOKEN`, then the sign-in saved on your computer. [Connect GitHub](connections.md#connect-github) saves the same one.

```mermaid
flowchart TD
  O["Open PR, once you agree to the text"] --> S{Signed in?}
  S -->|yes| P[Push the branch, open the pull request]
  S -->|no| A[Ask on the thread. Nothing is pushed]
  A -->|"token, or the GitHub CLI's sign-in"| C{GitHub accepts it, and it can push?}
  C -->|yes| P
  C -->|no| R[Say why. An earlier sign-in stays]
  P -->|a permission is missing| N[Name it, and ask again]
```

- **Token.** The link opens GitHub's form with **Contents** and **Pull requests** set to read and write. Pick the repository there.
- **GitHub CLI.** Studio offers it when `gh` is signed in. It copies the token only after you choose it.
- **Terminal.** In `agent-forge chat`, `/threads <id> pr` asks the same questions.
- **Agents.** With this sign-in, an agent's `git_push` and `create_pr` ask you each time, even at **Full access**, and are refused when nobody can answer.

## Folders that are not git repositories

Threads also run in a plain folder. Studio keeps a private git copy of the folder under `~/.agent-forge/folder-copies/`, never inside it, and refreshes the copy each time a thread starts. Heavy or generated directories such as `node_modules/`, `.venv/` and `__pycache__/` are not copied. The line at the top of the Super-Agent names what was left out. A folder with more than 20,000 files is too big to copy: make it a git repository instead.

**A folder that holds several repositories.** Studio names them at the top of the Super-Agent. In a Docker or Linux sandbox, a thread and its check see each one as a repository with a single commit: its files as the thread started. `git status`, `git diff` and builds that look for `.git` work. Earlier history, other branches, tags and remotes are missing, so a version number taken from them differs. What a thread commits there is dropped; its changed files are its work. On macOS the threads see these folders without git data. The first 50 repositories get it ([ADR-078](../adr/078-threads-see-repositories-inside-a-folder.md)).

- Bring the work in with **Apply all**, as in a git folder, with the same check and **Undo**. **Merge** and **Open PR** are hidden, because there is no branch or remote.
- The **Merge into my branch** policy applies finished threads to the folder instead. **Open a pull request** waits for you.
- **Make it a git repository**, at the top of the Super-Agent, runs `git init` and commits the folder's files, with the heavy directories listed in `.git/info/exclude`. Afterwards Merge and pull requests work. Apply or finish the threads started on the private copy first; they stay with the copy.

## How to test it

```bash
pytest tests/unit/test_super_thread_batch.py tests/unit/test_super_threads.py -v
(cd apps/studio && npx vitest run src/__tests__/ThreadBatchBar.test.tsx)
```

## Related

- [Super-Agent in Studio](studio-super-agent.md)
- [ADR-060: Finished threads are applied together](../adr/060-apply-finished-threads-together.md)
- [ADR-058: One chat with a role per turn](../adr/058-one-chat-with-a-role-per-turn.md)
