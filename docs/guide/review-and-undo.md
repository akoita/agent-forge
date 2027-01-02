# Review and undo

See exactly what the agent did, keep the good parts, and take back the rest.

## Read the receipt

Each turn that used a tool ends with a **Turn receipt**. Click it to open it.

| Line | What to look for |
| --- | --- |
| Files changed | A file you did not expect. Click it to open it. Files that a command changed or deleted are not listed: see them under **Changes**. |
| Commands run | Whether your tests ran, and whether they say `ok`. |
| Problems reported | What the agent could not do, such as a missing tool. |
| Verification | The result of the separate check, when one ran, and the sandbox that ran it. `sandbox not recorded` means an older record, or a check that never started. |

**Copy as Markdown** copies it, for example into a pull request.

### Files to check

Programs on your computer, such as your editor and Git, run what editor settings and Git hooks say. The receipt has a note when a turn made such files:

| Note | What to do |
| --- | --- |
| These new files are held outside the project | They are not in your project. Choose **Read them** to see what they say, then **Keep in the project** or **Remove**. |
| Look at these files before you open this folder in an editor | They could not be moved out, or put back as they were. Read them yourself first. The chat also warns you as soon as it happens, and Agent Forge tries again after each command. A folder named `.agent-forge-held-…` holds files that Agent Forge could not finish moving. |
| Check before you commit or open this folder in an editor | Files that were already there, or that your access level allows, changed. Read them, or rewind the turn. |
| New hidden files or folders | For your information. |

Held files wait until you answer, even after you close Studio.

The mark at the top right sums up the last turn:

| Mark | Meaning |
| --- | --- |
| Running | The agent is working. |
| Unchecked | The turn changed files and no separate check ran. Normal when you work with the Agent, even if it ran your tests. |
| Passed | A separate check ran after the work and passed. |
| Failed | The separate check failed, the turn hit an error, or you stopped it. |

There is no mark after a turn that edited no file, such as an answer to a question, or after the Super-Agent handed out work: each thread shows its own result.

Click the mark to see the last command and its output. **Rerun** runs it again, and **Ask agent to fix** writes the request for you.

[Super-Agent threads](super-agent.md) and [`agent-forge run`](terminal.md#let-it-finish-a-task-alone) run a separate check with the command you give them.

## Accept or reject changes

Choose **Changes** at the top right.

- **Accept** marks a change as read. The file already has it.
- **Reject** takes back only that change.
- The keys `j` and `k` move between changes, `a` accepts and `r` rejects.

To see changes before they reach your files, switch from **Live** to **Staged**. The agent then works on a copy, and **Accept** writes to your folder.

## Go back

Move the mouse over one of your messages and choose **Rewind**.

![The Rewind menu on a message, with its three choices](images/rewind.png)

| Choice | Files | Chat |
| --- | --- | --- |
| Rewind files and conversation | Back to before that message | Back to before that message |
| Rewind files only | Back to before that message | Stays |
| Rewind conversation only | Stay | Back to before that message |

Going back to an older message also takes back everything after it, **including your own edits since then**. To try another way and keep the first one, choose **Fork** instead: it opens a second chat from that point.

Rewound by mistake? If you have the `agent-forge` command, run `agent-forge chat --resume latest` in the project's folder and type `/rewind undo`. Your files come back. Removed messages do not.

## See what you kept

Click the branch name in the top bar. **Merged with Agent Forge** counts the changes that reached your main branch, and lists them with their dates. In a terminal, run `agent-forge merged` in the project's folder.

- A change counts once, when it is on the main branch. It does not matter whether you committed it, merged it or used a pull request.
- A pull request merged on GitHub counts after you bring it to your computer, with `git pull` or **Update**.
- A change that you mostly rewrote before you committed it does not count.

The count is made on your computer and is sent nowhere.

## See what a month cost

Click the branch name in the top bar. Under the merged changes, the section named after the current month shows:

- **Verified changes:** how many Super-Agent threads finished with a passing check.
- **Model cost:** what the month's model calls cost, and the cost for each verified change.
- **Asked you:** how often a thread needed your answer, and how long those requests waited.
- **Rollbacks:** merged changes that were reverted on the main branch.

In a terminal, run `agent-forge factory-report` in the project's folder. Add `--month 2026-11` for another month, or `--output-format markdown` for a page you can keep. The numbers come from your computer only.

## What cannot be undone

- Files that Git ignores, and files over 10 MB, are not saved, so Rewind leaves them.
- Saved points last 14 days.
- Anything sent outside your computer stays sent, such as a comment on GitHub.

Rewind is not a backup. Commit work you care about.
