# Troubleshooting

Find the message or the problem, then the fix. Studio's error cards also have buttons for the usual fixes.

## Installing and starting

| Problem | What to do |
| --- | --- |
| The computer says the app is not safe or not verified | Expected: the app is not signed. See [install](install.md#1-install-the-studio-app). |
| Windows: Studio does not start | Open **Ubuntu** from the Start menu. If it does not open, [set up WSL](install.md#windows-set-up-wsl-first). Then choose **Try Again** in the app. |
| Studio in the browser says **Disconnected** | Open the link that `agent-forge studio` shows in the terminal. |
| No **Update to** button, but a new version is out | Install the new file over the old one. |

## Sandbox

| Message | What to do |
| --- | --- |
| The agent's sandbox could not start | [Prepare the sandbox](install.md#2-prepare-the-sandbox), then **Try again**. |
| `setting up uid map: Permission denied` | Ubuntu blocks the sandbox. [Allow it once](../getting-started.md#bubblewrap-fails-on-ubuntu). |
| Docker is not running | Start Docker, then **Try again**. |
| A command or a check says `command not found`, and the project has a devcontainer | Its setup steps, such as `postCreateCommand`, do not run in the sandbox. [Install the tools in its image](../configuration-recipes.md#a-devcontainers-setup-steps-do-not-run). |
| The folder is on a disk that ignores upper and lower case | The sandbox cannot protect a project there, such as one on a Windows drive under `/mnt/c`. Move the project to your Linux home folder, for example `~/projects`, and open it from there. With Docker on a Mac, the default disk is such a disk: use a case-sensitive volume. |
| A command such as `node` or `java` is not found | Install that tool on your computer. On Windows, install it in Ubuntu. If it already works in your terminal, close Studio and open it again: Studio reads where your tools are when it starts. |
| A program such as `git` was "found only inside a project" | Agent Forge does not start a program from a folder the agent can write. Install it outside the project, or start Agent Forge from a terminal where the project's own environment is not active. |
| A build in one project of a folder shows another version than on your computer | Your folder holds several repositories. Threads get their files but not their history or tags. Check the version in your own folder after you apply the work |
| The work "created a git repository inside the project" and nothing was committed | An agent's commit cannot hold a repository inside your project. Ask the agent again, and tell it not to create one. A Super-Agent thread saves such a folder as plain files instead, and says so in its activity. |
| The agent cannot commit or fetch inside a submodule | A submodule's git data is read-only for the agent. Do that step yourself, or open the submodule as its own project. |
| The agent cannot change a folder that `.vscode` or a Git hooks link points to | Programs on your computer run what is in it, so it is read-only for the agent, like `.vscode` itself. Make that change yourself, or replace the link with a copy. |
| `agent-forge doctor` says Agent Forge runs from inside this project | The agent could change Agent Forge itself. Install it outside the projects you open with it. |
| `No space left on device`, or `The command was killed`, in a Docker sandbox | The sandbox keeps its caches and temporary files in memory. Ask the agent to delete what it no longer needs there, or to use fewer parallel jobs. For a large build, raise `memory_limit` under `[sandbox]` in `~/.agent-forge/config.toml`. |
| A thread could not download something and never asked you | Update the app: a thread now asks you to allow the site. If you declined or missed the question, tell the thread to try again. |

## Model and key

| Message | What to do |
| --- | --- |
| No API key is set for this provider | **Add an API key**, or choose a model from a company whose key you have. |
| The provider rejected the API key | Copy the key again, with no missing character. If it still fails, make a new one. |
| The model's quota is used up | Free keys have a daily limit. Wait, choose another model, or pay for a plan. |
| The provider is rate limiting requests | Wait a minute, then **Try again**. |
| The provider could not be reached | Check your internet connection or company network. |
| Stopped at agent-forge's step limit for one run (or token, cost or time limit) | This is a [limit in your own settings](stay-in-control.md#limit-the-cost), not your account. The work so far is kept. Choose **Continue with more budget**, or write `continue` in the terminal chat. For longer turns, raise `max_iterations` (steps) or `max_tokens_per_run` under `[agent]` in `~/.agent-forge/config.toml`. |
| Stopped after refused actions | You refused 3 steps in a row, or 20 in one turn. Send a message that says what the agent should do instead. See [stay in control](stay-in-control.md#answer-a-request). |
| The conversation no longer fits the model's context | Choose **Start a new conversation**, and say briefly where you were. |

## GitHub

| Message | What to do |
| --- | --- |
| Sign in to GitHub to open this pull request | Sign in on the thread. Studio then opens the pull request. |
| Your GitHub sign-in is not allowed to do this. It needs read and write access to **Contents** or **Pull requests** | Your token lacks that permission. On GitHub, edit the token and add it, or create a new one from the link on the thread. |
| This sign-in cannot reach your repository | The token does not include this repository, or your organization must approve it. Edit the token on GitHub. |
| The token in `GITHUB_TOKEN` is not allowed to do this | That variable comes before your sign-in. Fix it or remove it, then start Studio again. |

## Results

| Problem | What to do |
| --- | --- |
| It misunderstood | Rewind, then say more: the file, what you expected, how to check it. See [ask and steer](ask-and-steer.md). |
| It goes in circles | Press `Esc`. Ask it to explain the problem first, or choose a stronger model. |
| It says it is done, but it is not | Read **Commands run** in the receipt. Ask it to run your check and fix what fails. |
| A thread seems stuck | [See whether it still moves](super-agent.md#is-it-slow-or-stuck). |
| A thread's check did not finish in time | Your work is kept. [What you can do](super-agent.md#set-a-check). For a very slow project, allow more time: put `check_timeout_seconds = 3600` under `[sandbox]` in `~/.agent-forge/config.toml`, then run the thread again. |
| It fixed something that was already fixed | Your copy of the project was old. Click the branch name in the top bar: Studio looks for newer work and offers **Update**. The Super-Agent asks you before it starts on an old copy. |
| It cannot install a package | Allow package downloads when it asks. |
| I lost my own edits after a Rewind | [Take back the Rewind](review-and-undo.md#go-back). |

## Check your computer

If you installed the `agent-forge` command, this names what is missing and how to fix it:

```bash
agent-forge doctor
```

## Get help

Choose **Help → Report a problem** in Studio, or [open an issue](https://github.com/akoita/agent-forge/issues/new?template=bug_report.md). Issues are public, so leave out keys, private code and names. Say what you did, what you expected and what happened. **Help → About Agent Forge Studio → Copy details** gives your version.
