# The Super-Agent

Hand over several tasks at once. The Super-Agent splits them, works on each in a separate copy of your project, and gives you the results to review.

| | Agent | Super-Agent |
| --- | --- | --- |
| How it works | One task, with you, in your files | Several tasks at once, in separate copies |
| Your files change | While you watch | Only when you say so |
| Use it when | You want to follow along | You want to hand work over |

It costs more than the Agent, because each task has its own worker. This part of Agent Forge is newer and less tested than the Agent.

## Hand over work

1. Choose **Super-Agent** under the prompt box, or **Hand them to the Super-Agent** in an empty chat. Your chat stays the same, so you can switch for one message.
2. Name each task:

   > In parallel: add a version() function to app.py with a test, and write a CONTRIBUTING.md that says how to run the tests.

3. Watch the cards. Each task is a **thread**, and it ends as **Ready** when its work is finished. Choose **Open** to follow one, or to send it a message. A message to a thread that is working waits until it finishes, then the thread runs again. Changed your mind? Choose **Remove** beside the waiting message.

![Two finished threads, both checked, with the Apply all button](images/super-agent.png)

## Set a check

Give the command that proves the work is right, and every thread must pass it:

1. With **Super-Agent** chosen, choose **Thread settings** under the prompt box.
2. Fill in **Check each thread with**, such as `npm test`, and choose **Save** at the bottom. One **Save** keeps everything in the panel.

Run that command yourself first. If it already fails, every thread that does not fix it fails too.

Without a check, threads end as **Ready, unchecked**: read those changes with more care.

A check may run for 30 minutes. If it needs longer, it is stopped and the thread keeps its work as **Ready, unchecked**. You can read the change, or choose **Open PR** and let your project's own checks on GitHub decide.

## Bring the work into your files

1. Choose **Review** to read the changes.
2. Choose **Apply all**. Studio puts the finished work together, runs your check on the result, and only then changes your files. If the check fails, your files stay as they were.
3. Choose **See changes** to look at what arrived. Not happy? Choose **Undo**. Both stay in the chat the work came from.

Changes arrive uncommitted, so you commit them when you are ready. If your project is on GitHub, Studio offers **Open PR** first instead: each thread becomes a pull request.

Choose **Open PR**, read the title and description, change what you want, then choose **Open pull request**. Nothing is posted before you choose it.

The description starts with what helps a reviewer most, taken from Agent Forge's own record and not from the agent's words:

| Line | What it tells you |
| --- | --- |
| **Check** | How the change was checked, and the result |
| **Changed its own check** | Whether the agent edited the tests, or a file that decides the check |
| **Not checked** | What nobody should take as checked |
| **Risk** | Low, medium or high, with the reasons, such as a dependency or database change |
| **Read first** | Up to five files to open first, and why |

The agent's report of what it changed and why comes after that.

The first time, it also asks you to sign in to GitHub, right on the thread. Then it opens the pull request:

- **Use the GitHub CLI sign-in** appears if you already use GitHub's `gh` command. Agent Forge copies that sign-in only when you choose this.
- Or follow the link to **create a token**. The permissions are already chosen: pick your repository, create the token, and paste it.

The agents can use the same sign-in, and must ask you before they push or change anything on GitHub.

## Tell an issue how its work went

Work that came from a [GitHub issue](terminal.md#take-work-from-github-issues) can report back on that issue. When it is done, or waits for a person, **Needs you** shows **Post the result on issue #12?**

1. Choose **Read the comment**. It opens as it will read on GitHub.
2. Choose **Post on GitHub**, or close it to decide later.

Each issue gets one comment. When the result changes, Studio asks again and updates the same comment. Choose **Don't post** to leave a result out: you are asked again only if it changes. People you invited cannot post, because the comment comes from your GitHub account.

## Is it slow or stuck?

Choose **Open** on the thread and look under **What it is doing**. It says how long the command has run, when it stops by itself, and what it downloaded or printed last.

- **still arriving**, or new lines: it is working. Wait.
- **it may be stuck**: nothing came for a minute. Some builds and tests are silent, so you can wait: the command stops by itself at the time shown, and the thread goes on. Or choose **Stop**.

You can also ask the Super-Agent, which sees the same.

## When a thread is queued

Threads share a token budget. When it is full, a new thread shows **Queued** and starts by itself when another one ends. To start it now, choose **Open**, then **Let it run**.

If you close Agent Forge first, the thread waits. Open it and choose **Let it run**.

## See what it costs

Open a thread to see the tokens it used and its cost, beside its status. The small line under a Super-Agent reply shows what that reply cost, without its threads. Costs are estimates from public prices.

## When a thread needs you

A thread marked **Needs you** waits for an answer. Its card says why:

| It says | What to do |
| --- | --- |
| The check failed | Its work is kept. **Check again** runs only the check, for example after you started a service it needs. **Try to fix** lets the thread correct its work. See [below](#when-the-check-fails). |
| It wants to reach a website | **Allow for this run** or **Decline**. The card lists every site in full. Allowing covers this run and the check of its work, nothing else. |
| Lines clash with yours | **Resolve with the thread**: it redoes its change on top of your files. |
| **Waits for you**, under **What it is doing** | It changed files that your editor or Agent Forge can run on your computer, such as `.vscode/tasks.json`. Read them, then merge or apply the thread yourself. |
| It reached a limit | **Continue with more budget** or **Start over**. |
| Your branch is behind | Other people's newer work is on GitHub, or wherever your project is shared, but not on your computer yet. **Update and start** brings it in first. **Start anyway** works on what you have. One answer covers every thread that waits for it. |

**Update and start** never overwrites your uncommitted changes. If they are in the way, it changes nothing and says which files.

## Protect your tests

A thread can pass its check by weakening a test. Name the files it must not change in `~/.agent-forge/config.toml`:

```toml
[verify]
protected_paths = ["tests/conftest.py", "tests/expected"]
```

A thread that changes one of them cannot land, even when its check passes. If you read the change and accept it, add `allow_check_changes = true` under `[verify]`, choose **Check again**, then remove that line.

Most new features add tests, so name single files rather than your whole tests folder. [More about protected files](../features/check-integrity.md).

A passing check can also end with **New and named like a word of the check command**, followed by file names. The thread added those files under a name your check command uses. Open them before you trust the check: with `agent-forge super`, such a change waits in your inbox and does not land by itself.

## Hold a thread to a spec you approved

A spec is a page that says what a change must do and which checks prove it. You approve it before the work starts. Name its file when you hand over the work:

```text
Fix the cart total against docs/specs/cart-total.md
```

The thread's card then says **Held to the spec you approved**, with the spec's title and the start of its digest. Compare that digest with the one you approved. When the thread finishes, the same line says how many checks passed and which failed.

- **The worker edited a frozen check file:** your approved version was used, and the edit is not in the change. The card names the file.
- **Checks are left to you:** no command decides them. Open the list on the card and do them before you merge.
- **The thread did not start:** the spec is not approved, or it changed since. The Super-Agent tells you which, with both digests.

To be sure nobody changed the spec, give the digest you approved in your message: "against docs/specs/cart-total.md, digest 9948a79b8e0f...". [How to write and approve a spec](../features/change-specs.md).

## When the check fails

Choose **Open** on the thread and read **Check output**. Then pick one:

- **The work looks right, and something else was missing**, such as a service that was not running: fix that, then choose **Check again**. It costs nothing, because no model runs.
- **The work is wrong:** choose **Try to fix**, or send the thread a message with what to do. It continues from the work it already did.
- **You do not want it:** choose **Discard**. This deletes the thread's work.

If it says that the change touches files that decide whether it passes, the thread changed a file you protected. **Try to fix** asks it to put the file back. To accept the change instead, see [Protect your tests](#protect-your-tests).

You cannot apply or merge the work until its check passes. You can also ask the Super-Agent, for example "run only the check again".

## If you run a finished thread again

A message to a finished thread runs it again. Its finished work is not lost:

- **You choose Stop:** the thread goes back to the finished work, with the same buttons as before.
- **The new run fails:** choose **Use earlier result** to go back.

## See only what waits on you

When several people share a project, tell Agent Forge who you are, with the name you use on GitHub:

```toml
# ~/.agent-forge/config.toml
[super_agent]
person = "your-github-login"
```

**Needs you**, above the threads, then lists **Yours** first: decisions assigned to you, and those nobody owns. **Team** shows the rest, each marked with who it waits on.

Work from a GitHub issue waits on the issue's assignees. A risk-lane rule can name owners too, such as a database team for migrations. In the terminal, `agent-forge super inbox` shows the same list; add `--team` for all of it.

### Share the queue with a team

People you [invite to Studio](projects-and-chats.md#invite-someone-to-a-chat) see the same **Needs you**. Studio knows each of them from their sign-in, so they need no `person` setting.

- **Assign an item:** select **Assign** on its card, type the names separated by commas, and save. An empty box gives it back to anyone. The names you type replace the ones from the issue or the risk lane. Hover the **for ...** label to see who assigned it. In the terminal: `agent-forge super assign <item id> ben dee`.
- **Who can answer:** you, and collaborators. A collaborator invited with `--ceiling review` can answer questions only: approving, or accepting a review, can land work. A viewer reads the queue only. The buttons are off for someone who cannot answer.
- An answer given by an invited person is recorded with their name.

## When a thread could not download something

Threads start without internet. A thread that stopped because of it says so on its card:

1. Choose **Change thread network** on the card. If you do not see it, choose **Thread settings** under the prompt box.
2. Under **Thread network**, pick **Package registries only**, then **Save**. It opens only the sites your project's packages come from.
3. Run the thread again: ask the Super-Agent, or open the thread and send it a message.

When a report or the Super-Agent names **Thread settings**, choose those words to open them.
