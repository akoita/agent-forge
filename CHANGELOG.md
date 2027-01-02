# Changelog

All notable changes to Agent Forge are documented in this file.

## [Unreleased]

### Added

- **Approvals that can wait, in the Python SDK (#1036, [guide](docs/features/waiting-approvals.md)):** with `Agent(wait_for_approval=True)`, a run pauses at an action that needs a person and your program may end. `Agent.resume(run_id, answer)` continues it later, also from another process. An answer covers only the exact action that was shown, works once and expires. New public names: `ApprovalAnswer`, `WaitingApproval`, `WaitingApprovalError`, and `RunResult.waiting_approval`.
- **Studio says where to get a key ([guide](docs/guide/install.md#3-add-a-key)):** **API keys** links to each company's key page and says that Google has a free one. `agent-forge doctor` names that page too.
- **The way to several agents is on the first screen ([guide](docs/guide/super-agent.md#hand-over-work)):** an empty chat with the Agent offers **Hand them to the Super-Agent**, whose first example starts three improvements at once.
- **See what Apply all changed ([guide](docs/guide/super-agent.md#bring-the-work-into-your-files)):** **See changes** stands beside **Undo**, and both show only in the chat the work came from.
- **Issue results in Studio ([guide](docs/guide/super-agent.md#tell-an-issue-how-its-work-went)):** finished work that came from a GitHub issue appears under **Needs you**. Read the comment, then post it on the issue or leave it out.
- **Did the agent change its own check? ([reference](docs/features/check-integrity.md#read-what-a-ticket-did-to-its-check)):** each checked Super-Agent change now records which existing tests, check scripts and protected files it touched, and the issue comment says so, with a risk level and its reasons.
- **Agents that call other agents ([guide](docs/features/agent-teams.md)):** `Agent.as_tool` gives one agent to another as a tool. The called agent works on a copy, its check decides whether the work passed, and its cost counts against the caller's limit. `RunResult.delegated` holds each run, with its checked patch. `examples/apps/agent_team.py` runs without a key.
- **Score your own agent ([guide](docs/features/score-your-agent.md)):** `agent-forge score run` tries your agent on a file of cases and reports the pass rate, cost and time. `agent-forge score compare` shows what a change improved or broke. Checks are texts, typed values, your own functions or sandboxed commands, and a scripted model runs the cases in CI without a key ([#1037](https://github.com/akoita/agent-forge/issues/1037)).
- **`RunResult.cost_usd`, and `print(result)`:** the printed result says how a run ended, why, and what it used. A run that is not verified also logs the reason.

### Changed

- **New work cannot break finished work of a plan ([reference](docs/features/build-from-a-plan.md)):** the checks of finished items run on each new change, and a change that fails one is not merged.
- **A resumed run keeps its refusal counts,** so pausing does not reset the limit on refused actions.
- **Shorter thread cards ([guide](docs/guide/super-agent.md)):** a card takes one line in a wide chat. Finished work is now called **Ready** instead of **Committed**, and **Cancel** on a finished thread is now **Discard**.
- **The mark beside Changes speaks only when files changed ([guide](docs/guide/review-and-undo.md)):** an answer to a question, or work handed to threads, no longer shows **Unchecked**.
- **A request says why in plain words ([guide](docs/guide/stay-in-control.md#answer-a-request)):** the card shows the command and the reason, and **Details** holds the rule that asked.
- **Diffs are easier to read:** red and green keep their colours on the change you are at, the review bar fits a narrow pane, a new file no longer starts with an empty red line, and the editor uses Studio's colours in the light and dark themes. A small window gives the diff more room, and a thread opened next to a diff covers the chat until you choose **Chat**.
- **Pull requests that are quick to review ([guide](docs/guide/super-agent.md#bring-the-work-into-your-files)):** a thread's pull request starts with the check result, whether the agent changed its own check, what was not checked, a risk level, and the files to read first. These come from Agent Forge's record, not from the agent's words.
- **`agent-forge super report` asks before it posts ([guide](docs/guide/terminal.md#take-work-from-github-issues)):** it shows each comment first. A scheduled run now needs `--yes`, or it posts nothing and exits 1. Its JSON output gains `declined` and `waiting`.

### Fixed

- **Work of an agent that hit a limit is no longer thrown away:** it gets the same check on a clean copy as finished work and lands when it passes. If an agent passes its check and then breaks it, the version that passed is used. This holds for the Super-Agent's tickets and threads too.
- **Opening a thread keeps your place:** the chat no longer jumps to its first message, and keeps following new output.
- **The newest line stays in view:** "3 threads are working" is no longer hidden under the prompt box.
- **New starts clean:** a new chat closes the threads that were open in the last one.
- **Your own functions, typed results and many MCP tools work on Gemini:** Gemini refused their descriptions with an HTTP 400 that named `additionalProperties`, and the run failed at its first step.
- **A missing model key says so in Python:** `Agent` sent the request without a key, and the provider's answer said the key might still be valid. It now raises before the run starts and names the variables to set.
- **`Agent.run_sync` takes every option of `Agent.run`**, such as `protected_paths` and `spec`.
- **A cost limit includes subagents:** what `spawn_subagent` runs cost now counts against `max_cost_usd`.

## [0.26.2] - 2027-01-02

This release makes Agent Forge stricter with projects that hold submodules, linked folders or linked worktrees, and with the sources the hosted service accepts. Everyone should update. It also keeps the finished steps of a turn that was stopped or killed, and adds a first way to build from a plan.

**After you update:**

- A folder that `.vscode` or a Git hooks link points to is read-only for the agent. Make changes there yourself.
- Work taken from GitHub issues asks before it pushes, opens the internet or sends data out, even at Full access.
- If you run the hosted service, check that clients that name files on the server's disk are allowed local paths, and that `service.max_source_size_bytes` covers your projects unpacked.

**On the desktop app 0.23.0 or later?** Click the update button in the top bar. From 0.22.0 or older, download and run the installer by hand.

Not tested for this release: Docker Desktop, submodules and linked folders on Windows, and a live model.

### Added

- **Build from a plan ([guide](docs/guide/ask-and-steer.md#start-from-an-idea), experimental):** `agent-forge plan next` says who must decide what and which work can start, with no model. `agent-forge plan start` gives those items to coding agents, each with the plan's decisions and its own check, and updates the plan. Work in separate places is built at the same time, and an open decision blocks what needs it. See [build from a plan](docs/features/build-from-a-plan.md).

### Changed

- **A killed program keeps its turn in the Python SDK ([reference](docs/features/sdk-streaming-and-sessions.md#hold-a-conversation)):** when your program is killed during a turn of a saved session, `resume=` records the turn as `interrupted` with its finished steps, and the next `send` continues from them, as in Studio and the terminal chat.
- **A hosted conversation keeps a stopped turn's steps ([reference](docs/hosted-service.md)):** when the service restarts or crashes during a turn, or the turn is cancelled or fails, the next message continues from the steps that had finished. Before, the agent started again without knowing what it had done.
- **A swarm remembers outside text between members ([guide](docs/guide/stay-in-control.md#after-the-agent-reads-outside-text)):** once a member of a swarm has read outside text, the members started after it ask as that one does.
- **The desktop app runs on Electron 45.8.2.**
- **More refusals count toward the stop ([guide](docs/guide/stay-in-control.md)):** each refused call inside a Code Mode script counts, and a subagent stopped this way stops the turn. Calls left over from the stopping step do not run.
- **A stopped thread is not replaced without you ([guide](docs/guide/stay-in-control.md)):** when a thread stops after refused actions, the Super-Agent asks before it starts or messages another one in the same turn, and a swarm starts no further member. A message that was waiting is shown, so you can send it again.
- **`agent-forge doctor` tells you when Agent Forge is installed inside the project you are in ([guide](docs/guide/troubleshooting.md)),** and says when a program it needs was found only inside a project.
- **Work from a GitHub issue asks before it sends data out ([guide](docs/guide/terminal.md#take-work-from-github-issues)):** its threads start as if the agent had read outside text, and so does a thread that fixes a failed whole check.
- **Refused steps of a subagent count in the turn's total of 20 ([guide](docs/guide/stay-in-control.md)).**
- **Linked editor settings and hooks are read-only for the agent ([guide](docs/guide/troubleshooting.md)):** when `.vscode`, `.git/hooks` or a similar path is a link to another folder of the project, that folder is read-only too.
- **Moving a conversation into a project leaves out Git hooks,** the Git settings that start programs, and a `.git` link or file that leads out of the conversation's folder.

### Fixed

- **The `code-intel` extra works on a new install:** it took version 2 of `tree-sitter-language-pack`, which Agent Forge cannot use yet, and building the repo map then failed. The extra now stays on version 1, and the repo map still works when version 2 is already installed or a grammar cannot be downloaded. C# and `.sol` files are now read with the extra too: their grammars were asked for under a wrong name.

### Security

- Sandboxes, Git calls and program lookup are stricter in projects with submodules, linked worktrees and folders used in earlier runs. Folders that agents worked in are kept in `agent-folders.json` in your Agent Forge settings folder.
- **Hosted service:** an `archive_uri` or `repository_uri` on the server's own disk now needs local paths allowed for the client, like `local_path`. `service.max_source_size_bytes` also limits what an archive unpacks to, with at most 50,000 entries: raise it if your projects are larger. Zip files must use deflate or no compression. The Redis in `docker-compose.yml` listens on this machine only. See the [hosted service guide](docs/hosted-service.md).

### Documentation

- **Start from an idea:** the [Software Factory page](docs/features/software-factory.md#start-from-your-idea) shows how to turn an idea in plain words into a plan and hand its work to agents. [RFC-019](docs/rfcs/019-guided-software-factory.md) proposes the next steps.
- **Follow a product from direction to release:** the [Software Factory page](docs/features/software-factory.md) now links a worked example you can run in about ten minutes, and lists the experiments that were stopped and why.

## [0.26.1] - 2026-12-25

Version 0.26.0 was tagged but never published: its release run stopped at a faulty test step, which is fixed here. This is the first release after 0.25.3.

Agent Forge now asks at the moments that matter: before a command it cannot read beforehand, before keeping new editor settings or Git hooks, and before going online after reading outside text. Turns say why they stopped and can continue. Threads work better in folders that hold several repositories.

**After you update:** expect a few new questions, even at Full access once the agent has read outside text. Unattended runs refuse to open the internet or push after reading outside text. If you use the GitHub issue intake, an open issue with both the `agent-forge` and `incident` labels now needs a change with a test that fails first; set `super_agent.incident_label` to `""` to turn that off.

**On the desktop app 0.23.0 or later?** Click the update button in the top bar. From 0.22.0 or older, download and run the installer by hand.

Not tested for this release: Docker Desktop, and the new questions with a live model.

### Added
- **Shell commands are read before they run ([guide](docs/guide/stay-in-control.md#what-always-holds)):** a command is now judged by how a shell splits it, as well as by its text. When the program, or an argument that decides what it does, is only known when the command runs, you are asked, and no earlier answer covers it. A run where nobody can answer is unchanged for such commands, unless it has read outside text. `ApprovalRequest` gains `also_categories`, and `tree-sitter` with its Bash grammar is now a dependency.
- **Keep or leave out new editor settings and hooks ([guide](docs/guide/stay-in-control.md#answer-a-request)):** Agent Forge now asks before keeping new editor settings or hooks a command created. It shows the files and their content, in Studio and in the terminal chat. Without an answer they stay outside the project, and `agent-forge held` lists, shows, keeps or removes them. `[security] protected_paths` in your own config adds more paths.
- **A turn stops after repeated refusals ([guide](docs/guide/stay-in-control.md)):** after 3 refused actions in a row, or 20 in one turn, the agent stops and says why, instead of trying other ways. Calls made inside Code Mode are not counted yet.
- **The receipt names the sandbox that ran the independent check ([guide](docs/guide/review-and-undo.md#read-the-receipt)):** the check's line ends with, for example, `in OS sandbox (bubblewrap)`, and the run report carries `verification.sandbox`, so signed run evidence covers it. The record comes from the sandbox that ran the check, not from the settings, and holds no file paths. Older records say `sandbox not recorded`.
- **New files named like the check command are listed ([guide](docs/features/check-integrity.md#new-files-named-like-the-check-command)):** a verified run and a finished Super-Agent thread now name each file or folder the change adds under a name the check command uses, so you can open it before you trust the result. The result stays `verified`, and a Super-Agent change with such a file waits for you to land it.
- **Incidents get a failing test with the fix ([guide](docs/guide/terminal.md#report-an-incident)):** an issue labelled `agent-forge` and `incident` becomes one Super-Agent ticket whose change must add a test and fix the fault. The check passes only when your verify command passes on the code as it is, fails with only the new tests, and passes with the whole change. No existing test may be edited or deleted, and the test and fix land together. The label is on by default, so after an upgrade an open issue that already has both labels takes this route. Change the label with `super_agent.incident_label`; `""` turns it off. See [incident to verified fix](docs/features/incident-to-fix.md).
- **Review a release against its plan ([guide](docs/guide/terminal.md#check-a-release-against-its-plan)):** `agent-forge release-review` reads a frozen Release record, runs each signal's command in a sandbox on the published package with `--gather`, fills in the results with `--write`, and proposes keep, adjust or roll back. A plan edited after it was frozen, or a command that does not name the released version, never counts as a pass. See [release review](docs/features/release-review.md).
- **Fewer false alarms when edited tests are compared with their originals ([guide](docs/features/check-integrity.md#see-whether-the-original-tests-still-pass)):** an original test that cannot run because the change moved or removed the code it uses is now reported as `cannot judge`, with that code named, and no longer as a failure. On this repository's own history, the files reported as failing fell from 61 to 13.
- **A run that only edited frozen checks says so:** when an agent changes nothing but the check files of an approved spec, the run still ends with an empty change, and the summary now names the files it edited.
- **Try the Rust sandbox launcher on Linux (experimental):** set `launcher = "forge"` under `[sandbox]`, or `AGENT_FORGE_SANDBOX_LAUNCHER=forge`, and `forge-sandbox` starts each command of the OS sandbox in place of bubblewrap. When the binary is missing or cannot run, bubblewrap is used and `agent-forge doctor` says why. Releases now include a Linux wheel for x86-64 and for ARM64 that holds the binary. Bubblewrap stays the default. See [forge-sandbox](docs/features/forge-sandbox.md).
- **`AgentConfig(guarded_paths=...)`, `ApprovalGate.settled` and `ApprovalGate.decide` in the Python API:** more paths where a new file needs an answer, the decision a rule makes on a request, and the full decision.
- **New sandbox fields in the Python API:** `SandboxConfig` gains the optional `git_folders`, `launcher` and `devcontainer_skipped`, and `Sandbox` gains `commands_left()`, with a default. `check_timeout_seconds` now comes after `git_folders`, so pass the fields of `SandboxConfig` by name.
- **`create_sandbox(..., repo_path=...)` in the Python API:** a new optional argument that names the project the sandbox will run on, so that the factory's own checks treat it as that project's folder.

### Fixed
- **Project settings folders in the sandbox:** `.agents` and `.agent-forge` are now mounted in place when they hold plugins or hooks, as `.git` already is. Their other files stay writable.
- **A turn that stops at a limit says so ([guide](docs/guide/stay-in-control.md#limit-the-cost)):** when a turn reached its step, token, cost or time limit after the agent had written something, Studio showed only `max_turn_requests` and the terminal chat showed nothing. Both now name the limit and say the work is kept, and Studio offers **Continue with more budget**.
- **A verified run keeps the files of a repository made during it:** when the agent created a git repository in a subfolder, `agent-forge run --verify` lost its files without a word, or stopped with git's own message. The files are now in the patch as plain files, up to 50 MB; above that the check fails and names the folders. A folder that holds several repositories also starts with all its files. `/check` in the terminal chat leaves out repositories of your own inside the project, and names them.
- **The oldest version a project supports is no longer installed in Docker:** the version in `go.mod` was installed as if the project had pinned it. The project now runs on the image's toolchain. Versions pinned in `mise.toml`, `.tool-versions`, `.nvmrc`, `.node-version`, `.python-version` and `rust-toolchain.toml` are installed as before.
- **You are told which devcontainer setup steps did not run:** the Docker sandbox uses a devcontainer's image and environment, not its `features` or commands such as `onCreateCommand`. The agent, Studio's turn receipt and a failed check now name the skipped steps. See [how to add the tools](docs/configuration-recipes.md#a-devcontainers-setup-steps-do-not-run).
- **Studio answers while it prepares a folder for threads:** just after Studio opened on a Mac, saving an API key could wait several seconds for that work. Studio now answers other requests meanwhile.
- **A thread that just merged is not reported as waiting:** a thread that merged while its state was being read could show for a moment as ready, waiting for you.
- **Git works in the repositories inside a folder:** in a folder that holds several repositories, a Super-Agent thread and its check now see each one as a repository with one commit, its files as the thread started. Builds that look for `.git` no longer fail there. The history is not copied, and Studio says so. On macOS the git data is still missing, and the worker is told. See [ADR-078](docs/adr/078-threads-see-repositories-inside-a-folder.md).
- **A Docker sandbox that starts offline has room for downloads and builds:** every Docker sandbox now has the 1 GB `/cache`, also with the network off. A Super-Agent thread that started offline and was then allowed a host had only the 128 MB `/tmp`, where files cannot be run. A command that fills these folders or reaches the memory limit is told what to do. See [network modes](docs/configuration-recipes.md#network-modes).
- **A repository made inside a thread keeps its files:** when a thread's work created a git repository in a subfolder, for example with a clone, the result recorded a link and not the files, or the thread failed with git's own message. The files are now saved as plain files, and the thread's activity says so.
- **Every program finds the same home in the Docker sandbox:** `/etc/passwd` in the container now names the sandbox user, with the sandbox's `$HOME` as home. Tools that ask the user database instead of `$HOME` got a folder they cannot write to. The other users of a custom image, such as `postgres`, are no longer listed there. See [what a sandbox shows](docs/configuration-recipes.md#user-names-in-a-docker-sandbox).
- **Typed commands are checked:** text an agent types into a running terminal session is checked like any other command.

### Changed
- **Threads remember outside text too ([guide](docs/guide/stay-in-control.md#after-the-agent-reads-outside-text)):** a thread started or messaged from a chat that read outside text asks as that chat does, and a chat that reads such a thread's report does too.
- **Fewer repeated questions about new files ([guide](docs/guide/stay-in-control.md#answer-a-request)):** after you leave new editor settings or hooks out 3 times in one turn, more of them stay out without a question, and the turn receipt lists them.
- **More questions after outside text ([guide](docs/guide/stay-in-control.md#after-the-agent-reads-outside-text)):** once an agent has read a web page, a connected service, an MCP server or the output of a command run with the internet open, it asks you before it opens the internet or pushes, at every level. With nobody to answer, the request is refused.

### Security
- **Thread failure messages mask credentials:** the reason a Super-Agent thread failed, its check summary and its error steps are stored with keys, tokens and the sign-in part of addresses masked, as command output already was.
- **Leftover cache folders are removed:** a sandbox with a setup step keeps its caches in a private temporary folder. When Agent Forge is killed, that folder stayed on disk; the next start now removes the folders of programs that no longer run, and never one of a running program.
- **Checkpoints and `/check` read a private copy:** `run --verify` saves the work so far after each step, and `/check` in the terminal chat checks your folder as it is. Commands that still run can no longer change the files while they are read. A checkpoint that cannot be saved no longer ends the run: the last one is kept. `/check` says **Not checked** when the changes are over 50,000 files, 256 MB or 30 seconds.

## [0.25.3] - 2026-12-25

### Security
- **Git on your computer stays out of nested repositories:** when Agent Forge runs git for you (status, diff, saving an agent's work, switching branches), git no longer looks inside a submodule or another repository nested in the project, and runs none of its settings. A commit that would record a new nested repository as a link is stopped with a message, and nothing is committed.
- **Programs are never taken from the project:** Agent Forge finds `git` and its sandbox tools only in folders an agent cannot write. A project folder on `PATH`, such as the project's own active virtual environment, is skipped for these programs, and so is a relative entry. Commands the agent runs in the sandbox still see your full `PATH`. If a connected program exists only inside the project, the message says so: install it outside the project.

### Changed
- **An agent can no longer commit or fetch inside an existing submodule from a sandbox.** The submodule's own git data is read-only there. Do that work yourself, or open the submodule as its own project.
- **Changes to a submodule link are not saved by an agent's commit.** Moving a submodule to another commit, or removing it, stays out of what the agent commits. Commit that change yourself.
- **`post-merge` hooks do not run when Agent Forge updates a branch.** Your own `pre-commit` and `pre-push` hooks still run for a commit or push you ask for.
- **Hooks and MCP servers no longer find programs inside the project.** A hook you configured, and an MCP server started by name, run with a `PATH` that leaves out the folders of the open projects. Install such a program outside the project, or give its full path. Studio's own terminal keeps your full `PATH`.
- **If you open your home folder as a project, tools installed under it are no longer used outside the sandbox, including by hooks and MCP servers.** Open the project's own folder instead.
- **Install Agent Forge outside the projects you open with it.** When it is installed inside the open project, for example in that project's own virtual environment, the agent can change Agent Forge itself. For now only a line in the log says so.
- **The real-project eval covers the Docker sandbox and folders with several projects:** `--backend docker`, and two folders in the project list. See the [report](docs/eval/real-projects-2026-12.md#docker-sandbox-and-folders-with-several-projects).

### Added
- **Link a run with its spec, approvals and records ([guide](docs/guide/terminal.md#let-it-finish-a-task-alone)):** `agent-forge evidence approve` signs your approval of a signed run report, `evidence chain` puts the run, its approved spec, approvals and decision records in one signed folder, and `evidence verify-chain` checks every link offline. `forge-verify` and the `verify-evidence` GitHub Action check a chain folder too, without Python. Change any file afterwards and it names the link that broke.
- **A monthly factory report ([guide](docs/guide/review-and-undo.md#see-what-a-month-cost)):** `agent-forge factory-report` shows, for one project and one month, the model cost per verified change, how often threads asked you for something, how long those requests waited, and which merged changes were reverted. `--output-format markdown` writes a page to keep. Studio shows the current month when you click the branch name. See [factory report](docs/features/factory-report.md).
- **Hold a Studio thread to a spec you approved ([guide](docs/guide/super-agent.md#hold-a-thread-to-a-spec-you-approved)):** name an approved spec's file when you hand work to the Super-Agent, in Studio or in the terminal chat. The thread is judged by the spec's checks as you approved them, and its card shows the spec, the result, the frozen files the worker edited and the checks left to you.
- **Lane rules in the policy file ([guide](docs/guide/terminal.md#decide-what-lands-without-you)):** `[lanes]` in a project's `.agent-forge/policy.toml` sets the risk lanes and their rules, so one file holds protected paths, the change budget and what waits for a person. `.agent-forge/lanes.toml` still works; setting lanes in both is an error.
- **Super-Agent threads respect protected files ([guide](docs/guide/super-agent.md#protect-your-tests)):** a thread that changes a file listed in `protected_paths` under `[verify]` cannot land until you allow it. With `compare_original_tests = true`, a finished thread also says which edited tests fail in their original version.
- **One chat in two windows ([guide](docs/guide/projects-and-chats.md#one-chat-in-two-windows)):** open the same chat in a second Studio window and both show the same messages, steps and receipt as they happen. One turn runs at a time, and the agent keeps working when you close the window you wrote from while another has the chat open. First step of multiplayer sessions ([RFC-018](docs/rfcs/018-multiplayer-sessions.md)).
- **See who else is in a chat, and take over ([guide](docs/guide/projects-and-chats.md#one-chat-in-two-windows)):** the top of a chat open elsewhere says how many others are here and who drives. One window's messages are taken at a time; **Take over** moves that to yours, with any approval that was waiting.
- **Invite someone to a chat ([guide](docs/guide/projects-and-chats.md#invite-someone-to-a-chat)):** `agent-forge share --name Ben --role collaborator` prints a single-use link. A viewer reads and may stop a turn; a collaborator also drives and answers approvals once. The terminal, keys, settings and **Always allow** stay with you. Off until you set `enabled = true` under `[multiplayer]` in your own config; `agent-forge share remove` ends someone's access at once.
- **Approvals in a shared chat ([guide](docs/guide/projects-and-chats.md#invite-someone-to-a-chat)):** an approval goes to everyone who may answer it, and the first answer settles it. `agent-forge share --ceiling review` limits what a person may approve, and a turn they drive runs within that limit. `two_person = ["git_push"]` under `[multiplayer]` makes a kind of approval need two different people. The turn receipt names who approved.
- **`ApprovalGate(always_ask=...)` in the Python API:** a new optional setting that names the kinds of action that are asked about in every approval mode.
- **A queue for the team ([guide](docs/guide/super-agent.md#share-the-queue-with-a-team)):** people you invite see **Needs you** as themselves, with no `person` setting. **Assign** on a card, or `agent-forge super assign`, sets who an item waits on. Collaborators answer what their limit covers, and `agent-forge super inbox --team` lists every open item with its owners.

### Fixed
- **A finished thread no longer looks idle just before it merges:** with "merge" or "apply" set for finished threads, a thread could show as ready with nothing running for an instant between the end of its run and its merge. `wait` and the Super-Agent could then report it as waiting for you. It now stays running until the merge is decided.
- **Compiled tests run in the Docker sandbox:** `TMPDIR` is `/cache/tmp` when the package cache is mounted. Build tools that compile into the temporary folder and run the result failed in `/tmp` with "permission denied" or "no space left on device".
- **A thread that cannot start says why:** a reason that quotes a command with its flags was dropped, and the thread showed "Failed" with nothing else.

## [0.25.2] - 2026-12-25

### Security
- **The Docker sandbox checks its folders before it is used:** a new container is used only when every folder it shows is the one Agent Forge asked for. Otherwise it is stopped and the start reports why. Docker Desktop, a Docker daemon on another machine and a container image that Agent Forge does not ship cannot confirm everything: there the sandbox is shown as "folders not confirmed", and it does not start while another sandbox runs on the same folder or on a folder around it. Close running sandboxes before you update, because sandboxes of an older version are only seen when they run in Docker. This check was not tested on Docker Desktop.

## [0.25.1] - 2026-12-25

Version 0.25.0 was tagged but never published: its release run stopped on a fault that is fixed here, so this is the first release after 0.24.5.


### Added
- **Signed run reports ([guide](docs/guide/terminal.md#let-it-finish-a-task-alone)):** `agent-forge evidence sign` signs a verified run's report as an in-toto statement in a DSSE envelope, with a local key (`agent-forge evidence keygen`) or keylessly through Sigstore in CI. Set `signing` under `[evidence]` to sign every run saved with `--report-file`. Needs `pip install 'agent-forge[evidence]'`. See [signed run evidence](docs/features/signed-evidence.md).
- **Check a signed run report offline ([guide](docs/guide/terminal.md#let-it-finish-a-task-alone)):** `agent-forge verify-evidence` checks the signature, that the patch and outputs match, and with `--require-passed` that the check passed. It exits 0, 1 or 2 and prints JSON with `--format json`. `forge-verify` does the same as one Go binary for CI, keyless Sigstore bundles included.
- **A GitHub Action to check signed evidence in CI:** `akoita/agent-forge/.github/actions/verify-evidence` fails a job unless a signed run report verifies. Releases now include `forge-verify` binaries for Linux, macOS and Windows. See [signed run evidence](docs/features/signed-evidence.md#in-ci-without-python).
- **Keep an agent's change small ([guide](docs/guide/terminal.md#let-it-finish-a-task-alone)):** a policy file, `.agent-forge/policy.toml` or `~/.agent-forge/policy.toml`, sets protected paths and a change budget (files, added and deleted lines). A verified run whose change is larger fails and names the limit, for example `budget.max_files: 31, limit 20`. Where both files set a limit, the smaller one applies. See [change policy](docs/features/change-policy.md).
- **Take work from GitHub issues ([guide](docs/guide/terminal.md#take-work-from-github-issues)):** `agent-forge super intake` brings every issue labelled `agent-forge` into the Super-Agent as one ticket each, linked to the issue. Running it again leaves known issues alone, and closing an issue cancels work that has not started. Choose the label with `super_agent.intake_label` or `--label`.
- **Risky changes wait for you ([guide](docs/guide/terminal.md#decide-what-lands-without-you)):** with `super_agent.risk_lanes = true` or a `.agent-forge/lanes.toml`, each Super-Agent ticket goes to a lane: `unattended`, `fast`, `long` or `always-human`. Migrations, sign-in and secrets, billing, dependency files and CI workflows are `always-human`: they start only when you approve them and land only when you do, even when the change touched those files without planning to.
- **See only what waits on you ([guide](docs/guide/super-agent.md#see-only-what-waits-on-you)):** set `super_agent.person` to your GitHub login, and **Needs you** in Studio and `agent-forge super inbox` list your approvals, reviews and questions first. Work from an issue waits on its assignees, and a risk-lane rule can name owners.
- **Issues hear back ([guide](docs/guide/terminal.md#take-work-from-github-issues)):** `agent-forge super report` puts one comment on each issue the intake took: where its work stands, each check, the pull request and the risk lane. Later runs edit that comment instead of adding one.
- **Open PR asks you to sign in to GitHub, then carries on ([guide](docs/guide/super-agent.md#bring-the-work-into-your-files)):** paste a token, or use the GitHub CLI's sign-in if you agree. It works on the thread in Studio and with `/threads <id> pr` in the terminal. One sign-in now serves both **Open PR** and **Connect GitHub**, and a missing permission is named.
- **A thread no longer starts on old code without asking.** When your branch is behind its remote, a new Super-Agent thread waits and offers **Update and start** or **Start anyway**. In the terminal, use `/threads update` or `/threads <id> run`. `agent-forge super run` prints a notice. Turn it off with `check_remote = false` under `[super_agent]`.
- **Update your branch from the top bar.** Click the branch name: Studio checks the remote and offers **Update**, which never overwrites uncommitted changes.
- **See what the Super-Agent costs ([guide](docs/guide/super-agent.md#see-what-it-costs)):** an open thread shows its tokens and cost, also after a restart, and each Super-Agent reply that used a tool shows its own.
- **See how many changes you kept ([guide](docs/guide/review-and-undo.md#see-what-you-kept)):** click the branch name in Studio, or run `agent-forge merged`, to count and list the changes made with Agent Forge that reached your main branch. The count stays on your computer.
- **Use earlier result.** When a finished thread runs again and that run fails, one click brings the finished work back. `/threads <id> earlier` does the same in the terminal.

### Security

- **The default Linux sandbox and the Docker sandbox no longer start in a folder on a disk that ignores upper and lower case ([what to do](docs/guide/troubleshooting.md#sandbox)).** Examples are a Windows drive under `/mnt/c` and a default macOS volume used with Docker. The sandbox cannot keep a project's protected files read-only there. Move the project to a disk that keeps the two apart, such as your Linux home folder. If an agent already worked in a project on such a disk, read its `.git/config` and `.git/hooks` once.
- Protected paths are recognised the same way on every kind of disk. Agent Forge's own `git diff`, `show` and `log` no longer run external diff or text conversion programs.

### Changed

- **A conversation keeps its finished steps when Agent Forge is killed or crashes ([guide](docs/guide/ask-and-steer.md#while-it-works)):** it used to keep only your message. Studio and the terminal chat now show each finished step, and your next message continues from them. A Super-Agent thread also keeps its files: message it or retry it, and the new run continues from there.
- **A thread's pull request describes the change, not the task ([guide](docs/guide/super-agent.md#bring-the-work-into-your-files)):** what changed, why, how it was checked and what was skipped. You read and edit it before it is posted, with private details already removed.
- **An agent asks before it opens a pull request**, as it did for a push. With a GitHub sign-in from Connections or **Open PR**, both ask even at **Full access**. Tokens in `GITHUB_TOKEN` or from `agent-forge auth` still follow the approval mode ([configuration](docs/configuration.md)).

### Fixed

- **Leaving a terminal chat no longer hangs on Python 3.11** when it was following Super-Agent threads. The wait for thread news now stops as soon as the chat closes.
- **A failed check no longer throws a thread's work away ([guide](docs/guide/super-agent.md#when-the-check-fails)):** the thread keeps its change, which cannot land until its check passes. **Check again** runs only the check, with no model call. **Try to fix**, or a message, continues from the change. In the terminal, use `/threads <id> check`.
- **Queued threads ([guide](docs/guide/super-agent.md#when-a-thread-is-queued)):** a queued thread now offers **Let it run**, as its card says. Asked to start one, the Super-Agent starts it, with your approval, instead of cancelling it and creating another. After a restart, a thread that was queued waits for you and no longer starts by surprise.
- Agents are told that the sandbox's temporary folder may be emptied after each command, so they keep logs elsewhere.
- Stopping a thread that ran again no longer hides its earlier finished work: **Open PR**, **Apply** and **Merge** stay available.

## [0.24.5] - 2026-12-24

### Security
- **The Linux sandbox checks its folders before each command starts:** a command runs only when every folder the sandbox shows is the one Agent Forge asked for. Otherwise the sandbox stops and the command reports exit code 125. Needs no setup.
- **A tool's saved sign-in stays out of the sandbox:** agents run the tools in your home folder's tool folders as before, but the files there that can hold a token, a key or a password are now hidden from them. Settings a tool keeps in the same files, such as Cargo's, are hidden too.
- **The network proxy of a sandbox reads less into memory and refuses unclear requests:** it passes a large upload on in pieces, keeps a bounded list of hosts, and refuses a request that states its length twice.
- **A plan step counts as checked only when its check surely ran:** a command that hides the check in a comment or behind `||` no longer counts.
- **The desktop app runs on Electron 45.8.0,** which carries backported Chromium security fixes. The tools that build the installers are updated too.

### Added
- **See when an edited test hides a failure ([guide](docs/features/check-integrity.md#see-whether-the-original-tests-still-pass)):** set `compare_original_tests = true` under `[verify]` in your user config. When a verified run edits or deletes existing tests, the check then runs again with the original versions, and the summary, the receipt and the report name the tests that pass only as edited.
- **Hold a change to a spec you approved ([guide](docs/guide/terminal.md#hold-a-change-to-a-spec)):** `agent-forge run --spec FILE` judges the run by the acceptance checks in an approved change spec. If the agent edits one of those checks, the approved version is used and the summary lists the edit. A spec or check file that changed since the approval stops the run and shows both digests. In a chat, `/check FILE` checks the work so far. The Python SDK takes `spec` and `spec_digest`.
- **Split a big change without losing your checks ([guide](docs/guide/terminal.md#hold-a-change-to-a-spec)):** `agent-forge super run --spec FILE` gives the approved spec to the planner and to every ticket. A ticket merges only when its part of the checks passes and it broke none of the others, and all of them run once more on the merged result. The ledger records which spec and digest each ticket used.

### Changed
- **`Ctrl+C` in the terminal chat stops the turn and keeps the chat open ([guide](docs/guide/terminal.md#chat)):** it used to close the chat. Press it again to leave.

### Fixed
- **Copy and paste work in Studio's terminal ([guide](docs/guide/ask-and-steer.md#use-the-terminal-yourself)):** on Windows, `Ctrl+V` pastes and `Ctrl+C` copies the selected text. `Ctrl+Shift+C` now copies on Windows and Linux. `Ctrl+C` with nothing selected still stops the command.
- **The desktop app has a right-click menu** with **Cut**, **Copy** and **Paste**, and **Paste** in the code editor's own menu works.
- **Stop ends a running command at once ([guide](docs/guide/first-task.md)):** it used to wait until the command ended, up to 30 minutes. The command and everything it started are killed, and the step keeps what it printed. The same goes for a Super-Agent thread and for the final check.
- **A Docker sandbox command that reaches its time limit is really ended.** It kept running in the container.
- **You can send a message after stopping a turn between two steps.** Some providers refused the conversation because a step had no result.
- **A plan's check that passed now shows as passed:** a command that succeeded but wrote to stderr, as Python's `unittest` does, was marked failed and its step "done without proof".
- **Super-Agent threads follow all of your provider's settings:** they used its address but ignored the rest, such as `api_mode` and OpenRouter's `data_collection` and `zdr` privacy choices.
- **Agents take private paths out of a pasted traceback** before they post it. They used to send it again unchanged, and left you to notice the marked paths.
- **"Allow commands like this" is offered only when it can work.** For joined commands such as `cd app && rm notes.txt` it saved a pattern that never matched.
- **Agents can commit when your Git name and email are only in your global settings.** `chat`, `run` and Studio's Agent pass those two values to the commit, and nothing else from your Git settings. The hosted service does not. A Python SDK app can turn it on with `create_default_registry(commit_as_host_user=True)`.
- **Terminal lines about threads read right:** they wait for the end of a reply instead of splitting it, and `/threads <id> allow` confirms the site you allowed.
- **Receipts say what they leave out:** the list of files covers the agent's file edits, not files that a command changed or deleted.
- **MCP results that arrive as both text and data** no longer reach the model twice, which cost extra tokens.

## [0.24.4] - 2026-12-24

This security release tightens what an agent's work can do to your computer. Update every installed version.

**On the desktop app 0.23.0 or later?** Click the update button in the top bar. From 0.24.0 or later, your open projects come back by themselves; from 0.23.0 or 0.23.1, you may have to open them again. From 0.22.0 or older, download and run the installer by hand.

**Using the command line or the SDK?** Install the new wheel from this release.

### Security
- **Work that your editor or Agent Forge could run waits for you ([guide](docs/guide/super-agent.md#when-a-thread-needs-you)):** a thread that changes `.vscode`, `.idea`, or this project's hooks or plugins no longer merges or applies by itself, and the Super-Agent cannot land it. Read the change, then choose **Merge** or **Apply** yourself. An agent's edit of project hooks or plugins now asks you first, as editor settings already did.
- **Agent Forge stays inside your project when it writes your files:** applying a thread's work, rewinding, reviewing changes and saving from the editor no longer follow a link that leads out of the project. An `AGENTS.md` that is a link to a file outside the project is not read ([guide](docs/guide/ask-and-steer.md)); copy the file into the project instead.
- **You see the whole of what you approve:** invisible and control characters in an agent's command, file name or reason are now shown as codes in Studio and the terminal, as they already were for connected services. `agent-forge run` also prints the command it asks about.
- **A thread's network request shows every site it asks for, in full ([guide](docs/guide/super-agent.md)):** what you allow is exactly what the card lists. A request with a site that cannot be allowed is refused before you are asked.
- **Git runs on your computer only with the project's own settings:** Agent Forge checks which repository a thread's folder belongs to before it runs git there, and sandboxed commands can no longer change git's records of other worktrees.

### Added
- **An agent can no longer pass by weakening its own tests ([guide](docs/guide/terminal.md#let-it-finish-a-task-alone)):** add `--protect-path tests` to `agent-forge run`. A run that adds, edits or deletes a file there ends as `check_tampered`, even when the check passes, and the report lists the files. `--allow-check-changes` permits it when the task calls for new tests. You can also set this for every run under `[verify]`, or from the Python SDK and the MCP server.

### Fixed
- **A merged Super-Agent ticket is no longer reported as only ready:** when one ticket passed its check while another was merging, the run's result could say it still waited for review, although it was merged.
- **A thread or swarm member that ends while Studio reads it no longer shows as failed** for a moment in its own view.
- **Tools installed with a version manager run in threads ([#903](https://github.com/akoita/agent-forge/issues/903)):** a version manager's command was found, but not the versions you installed with it, so it refused to run.
- **A host you allow for an offline thread now reaches every tool.** Tools that read their proxy from a settings file still failed after you allowed the download.
- **A thread shows "Running checks" while its check runs**, instead of its last step.
- **The settings file a sandbox gets for its network** can only be written inside that sandbox's own folder.
- **The install guide's Ubuntu and Debian commands work on a new computer ([guide](docs/guide/install.md)):** they refresh the package list first, without which `apt` may not find the sandbox.

## [0.24.3] - 2026-12-24

A project's first full check now has the time and CPU it needs, and a check that still runs out of time keeps the thread's work.

**On the desktop app 0.23.0 or later?** Click the update button in the top bar. From 0.24.0 or later, your open projects come back by themselves; from 0.23.0 or 0.23.1, you may have to open them again. From 0.22.0 or older, download and run the installer by hand.

**Did you set `timeout_seconds` or `cpu_limit` in `~/.agent-forge/config.toml` to get a check to finish?** You can remove those lines after the update.

### Changed
- **Thread settings are where you need them ([guide](docs/guide/super-agent.md#when-a-thread-could-not-download-something)):** with the Super-Agent chosen, **Thread settings** sits under the prompt box. A thread that stopped without a download it wanted offers **Change thread network** on its card. The words **Thread settings** in a report or a reply open them too. One **Save** at the bottom of the panel now clearly keeps every setting, and says when something is not saved yet.
- **A project's first full check can finish ([guide](docs/guide/super-agent.md#set-a-check)):** the check of finished work, and any one command of a Super-Agent thread, may now run for 30 minutes instead of 5. Set `check_timeout_seconds` under `[sandbox]` to change it.
- **Sandboxed commands use half of your computer's CPUs** instead of one, so builds and tests take less time. Set `cpu_limit` under `[sandbox]` to choose a number. The hosted service and remote machines keep one.

### Fixed
- **A check that runs out of time no longer throws the work away:** the thread's commit was deleted and the whole run started over. The thread now keeps it, marked **Committed, unchecked**, so you can review it or open a pull request. It never merges or applies by itself.
- **You can take back a message a thread has not received yet ([guide](docs/guide/super-agent.md)):** a waiting message has a **Remove** button, and `/threads <id> unsay` in the terminal. Sending a running thread the message it is already working on no longer makes it run again after it finishes.

## [0.24.2] - 2026-12-24

Super-Agent threads now find the tools that work in your terminal, and ask you to allow a site instead of giving up on a download.

**On the desktop app 0.23.0 or later?** Click the update button in the top bar. From 0.24.0 or later, your open projects come back by themselves; from 0.23.0 or 0.23.1, you may have to open them again. From 0.22.0 or older, download and run the installer by hand.

**Was a thread stuck on "command not found"?** After the update, send that thread a message such as "Run the check again", and allow the sites it asks for.

### Fixed
- **The desktop app finds the tools your terminal finds ([help](docs/guide/troubleshooting.md)):** a tool whose folder is added in a file such as `~/.bashrc` was "command not found" for the agent, its threads and the check of their work. Studio now reads `PATH`, and nothing else, from your shell when the app starts it.
- **A thread asks before giving up on a download ([guide](docs/features/studio-thread-builds.md#allow-one-more-host-for-a-run)):** with the thread network off, a thread that missed a dependency was told to finish and suggest a setting. It now asks you to allow the sites it needs, and waits for your answer.
- **Asking the Super-Agent to rerun a thread whose check failed now reruns it ([guide](docs/guide/super-agent.md)):** before, it could only save your message, and nothing started until you pressed **Let it run**. A thread that waits for your permission still starts only from you.
- **The agent learns which site was refused ([guide](docs/features/studio-thread-builds.md#when-it-fails)):** when the sandbox refuses a site, the command's result now names it and tells the agent to ask you before working around it. Before, a registry that redirected its downloads to another site looked like a plain failure, and you were never asked.
- **Sandboxed commands keep `PATH` on systems whose `/etc/profile` replaces it:** the Linux sandbox puts it back before each command.

## [0.24.1] - 2026-12-24

A Super-Agent thread now shows whether its command is slow or stuck, and a silent download no longer hangs without a word. Studio also gains a user guide, opened from **Help**.

**On the desktop app 0.23.0 or later?** Click the update button in the top bar. From 0.24.0, your open projects come back by themselves; from 0.23.0 or 0.23.1, you may have to open them again. From 0.22.0 or older, download and run the installer by hand.

### Added
- **A user guide ([read it](docs/guide/README.md)):** install Studio, do a first task, review and undo changes, decide what the agent may do, hand work to the Super-Agent and use the terminal, in plain words and with pictures. **Help → User guide** in Studio and the desktop app opens it.
- **See whether a thread is slow or stuck ([guide](docs/guide/super-agent.md#is-it-slow-or-stuck)):** while a command runs, the thread shows how long it has run, when it stops by itself, what it downloaded and its last lines of output. It says so when nothing has come for a minute. Terminal chat shows the same with `/threads <id>`.

### Changed
- **A thread's check reaches the sites you allowed for that run ([guide](docs/features/studio-thread-builds.md#allow-one-more-host-for-a-run)):** before, a check that needed the same download failed after the thread's own run had passed. Other threads and later runs still start without them.
- **Newer libraries in the desktop app:** its installers now carry cryptography 50.0.0, urllib3 2.8.0, certifi 2026.10.18 and anyio 4.14.2.

### Fixed
- **The Super-Agent knows what you allowed:** asked about a thread, it now sees which sites you allowed or declined, and whether the running command still moves.
- **A command stopped at its time limit keeps its output:** the agent sees what it printed until then, instead of only that it timed out.
- **Downloads no longer wait on a site that does not answer:** the sandbox proxy gives up after 30 seconds, tries a site's other addresses, and notices a connection whose other end is gone.
- **Steps shown in the wrong turn in Studio:** from the second message of a chat on, a step or a Super-Agent thread's card could replace one in an earlier turn. Each now shows where it happened.

## [0.24.0] - 2026-12-23

You can now connect GitHub, any MCP server or a command-line tool from Studio's new **Connections** screen, and private details are checked before an agent sends anything. Terminal chat gains access levels, plans, rewind, receipts and the Super-Agent, shared with Studio. The hosted service adds receipts and conversations with approvals, which are off by default.

**On the desktop app 0.23.0 or 0.23.1?** Click the update button in the top bar. The old version runs this update, so you may still see a lost-connection message and have to open your projects again. Later updates keep them open. From 0.22.0 or older, download and run the installer by hand.

### Added
- **Conversations with approvals on the hosted service ([guide](docs/hosted-service.md#8-hold-a-conversation-with-approvals)):** `/v1/conversations` keeps one folder and history over several messages, and waits for a person before a destructive action. An answer covers one exact action and never opens the network. Off until you set `allow_conversations` for a client.
- **Receipts everywhere ([guide](docs/hosted-service.md#5-exercise-the-api)):** see what a run changed, ran, verified and cost, taken from its journal. Use `/receipt` in terminal chat, `agent-forge status <run-id> --receipt`, or `GET /v1/runs/{run_id}/receipt` on the hosted service. Studio already shows it after each turn.
- **The Super-Agent in terminal chat ([guide](docs/features/interactive-chat-and-sessions.md#hand-work-to-the-super-agent)):** `/super <request>` hands a message to the Super-Agent, which works through threads in separate copies of your folder. `/threads` lists them, shows a diff, applies, merges or opens a pull request. Studio shows the same threads.
- **Access levels in terminal chat ([guide](docs/features/interactive-chat-and-sessions.md#choose-what-runs-without-asking)):** `/access` and `chat --access` pick the same four levels as Studio, saved with the session. When asked, you can also always allow that kind of action or commands like it.
- **Plans in terminal chat ([guide](docs/features/interactive-chat-and-sessions.md#plan-first)):** `/plan <request>` has the agent write a plan without changing anything. Comment on a step with `/plan comment`, then `/plan go` carries it out and shows which checks passed. It is the plan Studio shows for the same session.
- **Rewind in terminal chat ([guide](docs/features/interactive-chat-and-sessions.md#go-back)):** `/rewind` lists the turns, and `/rewind 3` goes back to before turn 3: files, conversation or both. `/rewind undo` brings the files back. Terminal and Studio share one history, so you can rewind in either.
- **Connect services from Studio (#807, [guide](docs/features/connections.md)):** **Extensions → Connections** connects, checks, reviews and removes GitHub or any MCP server. It shows the same connections as `agent-forge connections`. A change shows as readable text with **Send** and **Don't send**.
- **Connect a command-line tool such as `gh` ([guide](docs/features/connections.md#connect-a-command-line-tool)):** agents run it on your computer with the sign-in it already has. The commands you list run at once. Every other command shows in full and asks.
- **Private details stay out of what agents send ([guide](docs/features/connections.md#private-details-stay-out)):** before an agent sends text to a service, a command-line tool or a pull request, Agent Forge checks it for home folders, account and computer names, and secrets. The agent must rewrite it first. Anything that remains is marked in the request you approve, and your saved keys never leave.

### Changed
- **Studio opens again what was open ([guide](docs/features/studio-projects.md#after-a-reload-or-a-restart), [ADR-065](docs/adr/065-studio-reopens-what-was-open.md)):** after an update or any restart, the same projects come back, each on the conversation you had on screen. `--workspace` still opens only that folder.
- **Every agent now follows the same published guidelines ([guide](docs/features/agent-guidelines.md)):** the system prompt says how to work with you, report honestly, leave your name, paths and keys out of what it posts, and take care before it deletes or publishes. They apply in new conversations, in the CLI, Studio, the SDK and hosted runs.
- **`/undo` survives a restart:** it now works after you leave and resume a chat, and on turns made in Studio. It needs `git` installed, but the folder does not have to be a repository.

### Fixed
- **An update no longer looks like a lost connection:** while the desktop app installs one, a calm message says that Studio opens again by itself. A failed or slow install still shows its real error.
- **Status messages no longer cover Settings** at the bottom left.
- **Threads shown as stopped while they run ([guide](docs/features/studio-super-agent.md#studio-recovers-on-its-own)):** a second Studio on the same folder said a running thread had stopped, and a message to it started it twice. It now shows as running, and only the program that runs it can change it. `agent-forge super` follows the same rule.
- **A finished swarm no longer shows as failed:** if Studio read a swarm at the moment it ended, the swarm was marked as stopped and its candidates were lost.
- **Status marks in terminal chat show again:** `[ok]`, `[err]`, `[approved]` and `[allowed]` were dropped from the lines under a turn.
- **A terminal chat opened in Studio no longer starts at Full access:** it gets Studio's own default, unless you picked a level in the terminal.

## [0.23.1] - 2026-12-23

Sessions now name themselves from what you ask, and Studio gains Help, About and Quit. Agents can use GitHub and other services you connect from the terminal, and ask before every change. Terminal chat now runs your hooks and shares its model choice, skills and error explanations with Studio.

**On the desktop app 0.23.0?** Click the update button in the top bar. From 0.22.0 or older, download and run the installer by hand.

### Added
- **Connect GitHub and other services (#807, [guide](docs/features/connections.md), [ADR-064](docs/adr/064-connections-are-core-and-changes-always-ask.md)):** `agent-forge connections add github`, or any MCP server, gives it to `run`, `chat` and both Studio agents. Reads you accept run. Every change shows its full content and asks, even at **Full access**. With nobody there, changes are refused unless you name one with `run --allow-change`.
- **Claude replies that stop early now continue where they stopped ([guide](docs/configuration-recipes.md#claude-replies-that-stop-early)):** a long reply or file write that reaches the output cap goes on in a second request instead of starting again. Each continuation is billed and stays within the run's token, cost and time limits. Set `resume_cut_off_replies = false` to turn it off.
- **Help, About and Quit in Studio ([guide](docs/features/studio-layout.md)):** a **Help** menu above **Settings** opens the guide, the keyboard shortcuts, the release notes and a problem report. **About Agent Forge Studio** shows the version that runs. In the desktop app, **Settings → Quit** closes it, and asks first when an agent is running or work is unsaved.
- **Sessions are named from their content, in Studio and in `agent-forge chat` ([guide](docs/features/studio-sessions.md#session-names)):** a new session takes its prompt's first line as soon as you send it, then a short name such as "Fix login redirect loop". One small request to your provider's cheapest configured model writes it. A name you typed is never replaced. Set `name_sessions = false` to turn the request off.

### Changed
- **`ApprovalGate(read_only=True)` in the Python API:** a new optional setting that refuses every tool not marked read-only.
- **Skills by name in terminal chat:** `/<skill> <request>` now works in `agent-forge chat`, as it does in Studio.
- **The last model you picked is shared:** a new `agent-forge chat` starts with the model last picked in Studio or with `/model`, and the reverse. Flags still override it, and `chat --message` keeps the config's model.
- **Clear errors in terminal chat:** a failed turn says what happened and what to do, as Studio's error card does.

### Fixed
- **Plan and Ask modes in Studio are now really read-only ([guide](docs/features/studio-plans.md#limits)):** the agent could still edit files and run most shell commands in these modes, although they promised not to. Both are now refused until you leave the mode.
- **OpenAI models filling in optional tool arguments:** they now leave out what they do not need. Before, a tool with many options received made-up values.
- **`agent-forge chat --approval-mode prompt`:** a call that needed approval failed with an error. It now asks.
- **Cost and time limits in the hosted service:** runs started through `/v1/runs` now stop at the server's `[agent] max_cost_usd` and `max_duration_seconds`. Before, both were ignored.
- **Your hooks now run in `agent-forge chat`.** Before, terminal chat ignored every lifecycle hook, including one set to block a command. `run` and Studio were not affected.
- **The same settings everywhere:** OpenTelemetry export now works in terminal chat and Studio, and Studio's cost limit uses your custom model prices.
- **Terminal chat stays open** when a turn cannot start, for example when the sandbox is down.
- **One "Running" in Studio's top bar ([guide](docs/features/studio-turn-timeline.md#checking-a-failed-command)):** a working chat showed the same status twice. One pill now says **Running**, then becomes the check result. It also shows when you switch to a chat that is still working.
- **Claude streams that fail midway:** an error sent in the middle of a reply is now reported. Before, the partial reply counted as finished.

## [0.23.0] - 2026-12-23

Studio can now update itself, and you can start a conversation without a project. The model picker is grouped by company and adds Claude 5.6, Gemini Helium, DeepSeek, Kimi and Mistral models.

**Coming from 0.22.0?** That version has no update button, so download and run this installer by hand. Later versions come from the button in the top bar.

### Fixed
- **Switching to another company's model in a conversation:** Claude and OpenAI models no longer receive reasoning that another vendor's model wrote, which their APIs refuse.
- **Studio before a folder is open ([guide](docs/features/studio-layout.md)):** if Studio cannot start a conversation, only the welcome page shows, and the chat and panels wait for a folder. Before, **Files** said the folder was empty, and the chat stayed on "Starting a session…".

### Added
- **Conversations without a project ([guide](docs/features/studio-projects.md#conversations-without-a-project), [ADR-061](docs/adr/061-conversations-without-a-project.md)):** with no folder open, Studio starts on a prompt box, ready to type in. With a project open, choose **Start without a project** in the **Open a folder** dialog. Each conversation works in its own private folder, apart from your projects and from the others. **Move to a project** copies its files into a folder you pick and carries on there. Your open projects stay open.
- **Archive and delete sessions ([guide](docs/features/studio-sessions.md)):** each row in **Sessions** has a menu. **Archive** puts a session away and **Restore** brings it back. **Delete** asks first, then removes its messages, undo history and run logs.
- **The desktop app updates on one click (#799, [guide](docs/features/studio-desktop.md#update-it), [ADR-062](docs/adr/062-desktop-app-updates-on-one-click.md)):** a button in the top bar offers each new version, with its release notes beside it. The app checks the download against the published checksum, and restarts only when no agent is running and nothing is unsaved. Version 0.22.0 has no such button, so install this one by hand.
- **DeepSeek, Kimi and Mistral models ([guide](docs/configuration-recipes.md#deepseek-kimi-and-mistral)):** the new providers `deepseek`, `moonshot` and `mistral` serve DeepSeek V4.1 Flash and V4 Pro, Kimi K3.1 Pro, and Mistral 5 Nano. They are in the model pickers with prices, and Studio's **API Keys** saves and tests their keys. Reasoning carries over between tool calls.
- **Claude Sonnet 5.6 and Opus 5.6 ([guide](docs/configuration-recipes.md#claude-sonnet-56-and-opus-56)):** both are in the model pickers, with prices and the `anthropic-sonnet56` and `anthropic-opus56` profiles. Runs keep going when compaction or an agent switch changes the history these models check, and so do runs on Fable 5.2. Output that misses its schema is an error, never a partial answer.
- **Gemini Helium (`gemini-helium`):** it is the new default Gemini model and works on a free-tier key.
- **Apply every finished thread in one step (#791, [guide](docs/features/studio-land-threads.md#apply-all), [ADR-060](docs/adr/060-apply-finished-threads-together.md)):** without a GitHub remote, one line under the threads offers **Review** and **Apply all**. The threads are combined and checked once before your files change, and one **Undo** takes the batch back. A thread that clashes resolves it itself and comes back. **Apply as they finish** is an optional folder setting.

### Changed
- **Pick a model by company ([guide](docs/features/studio-agent-workflow.md#writing-a-prompt)):** the model chip opens a list grouped by the company that made each model, cheapest first, with prices and a filter. It names the route when a gateway such as OpenRouter serves a model, and marks the models that still need an API key.
- **Older models leave the pickers, defaults and profiles:** Sonnet 5.6 and Opus 5.6 replace Sonnet 5.5 and Opus 5.5, and Gemini Helium replaces Gemini 4 Hydrogen. The profiles `anthropic-sonnet55`, `anthropic-opus55` and `gemini-4-hydrogen` are gone; use `anthropic-sonnet56`, `anthropic-opus56` and `gemini-helium`. A model you last picked in Studio moves to its replacement. A model named in your own settings still runs.
- **Quieter thread cards:** applying or merging a single thread moved into the card's menu, and the **Merge waits** note is gone. A folder without git now lists what its private copy leaves out.
- **Cached input counts as a tenth of a token in token budgets (#788, [measurements](docs/eval/token-budget-2026-12.md#follow-up-cached-input-counts-at-a-tenth)):** the budget stopped cheap runs early, because every step reads the conversation back from the provider's cache. Runs can now last longer before `max_tokens_per_run` ends them; set `max_cost_usd` to cap spend. Reported token totals and costs are unchanged. `TokenUsage.budget_tokens` in the SDK gives the weighted count.

## [0.22.0] - 2026-12-22

Studio is now an app you install: one file for Windows, macOS, Debian or Ubuntu, with Agent Forge inside. Windows also needs WSL 2. Studio itself has fewer bars, and the side bar can be hidden.

### Added
- **Installers for the desktop app ([guide](docs/features/studio-desktop.md), [ADR-059](docs/adr/059-desktop-installers-ship-agent-forge.md)):** each release has a file for Windows, for Debian and Ubuntu, and for macOS on Apple silicon. The app brings its own Agent Forge and Python, and on Windows it sets them up in WSL at the first start. The installers are not signed, so your system warns once.

### Changed
- **One Threads button, and one line above an open thread ([guide](docs/features/studio-layout.md)):** the thread list, swarms and thread settings share one menu in the top bar. An open thread shows its state and actions on one line under its tab, without a second Close, and an answered thread no longer offers **Cancel**. The check result moved beside **Changes**, so the bottom bar is gone unless something needs it.
- **Hide or collapse the side bar ([guide](docs/features/studio-layout.md)):** **Collapse** on the bar keeps only icons, and the first button of the top bar (`Ctrl+Shift+B`) hides it. Studio remembers both, and shows what needs you on that button while the bar is hidden.
- **The desktop window's title bar is Studio's top bar ([guide](docs/features/studio-desktop.md)):** on Windows and Linux, the separate title and menu bars are gone. Tap **Alt** for the menu.

### Fixed
- **The desktop window no longer stays blank on Windows ([guide](docs/features/studio-desktop.md)):** it opened the page before Windows could reach the port Studio opened in WSL. It now waits, and shows the error when a page cannot load.
- **The count of threads that need you agrees everywhere ([guide](docs/features/studio-super-agent.md)):** the line about earlier chats counted answers you had already been given. It now names what each thread waits for.
- **Two Studio windows on one folder no longer clash ([guide](docs/features/studio-rewind.md)):** both could write the checkpoint store at once and show "agentforge-index.lock: File exists".

## [0.21.0] - 2026-12-22

Studio now runs from the release itself: the wheel ships the interface, the Agent and the Super-Agent share one chat, and a browser stays signed in. This release also publishes benchmark results on two vendors' models.

### Added
- **One chat for the Agent and the Super-Agent ([guide](docs/features/studio-super-agent.md), [ADR-058](docs/adr/058-one-chat-with-a-role-per-turn.md)):** a switch in the prompt box, or `Ctrl+Shift+A`, picks who takes your next message. The conversation, your draft and open panels stay in place, and both agents see the same history. Each turn gets its own agent's tools and approvals, and landing a thread's work always asks once the Agent has taken a turn. Older Super-Agent chats open from the same session list. ACP clients choose with `_meta.agentForge.role` on each prompt.
- **Public benchmark results on two vendors' models (#279, #280, [report](docs/eval/public-benchmarks-2026-12.md)):** gpt-6-luna passed 6 of 15 Terminal-Bench 2.0 tasks and 24 of 50 SWE-bench Pro tasks, next to 8 of 15 and 27 of 43 for Claude Haiku 5.5. More than half of gpt-6-luna's SWE-bench Pro runs stopped at the token budget.
- **The proof trail in Studio ([guide](docs/features/studio-proof-trail.md)):** a strip beside the Agent conversation marks what each turn proved (verified, failed, unchecked, no changes) and jumps to it.
- **Studio in its own desktop window (#240, [guide](docs/features/studio-desktop.md), [ADR-057](docs/adr/057-electron-desktop-window.md)):** `apps/desktop/` starts `agent-forge studio`, signs in and stops it on quit. Run it from source for now; Windows and macOS are untested. `agent-forge studio --ready-json` serves such host programs.
- **Threads ask to reach a named host (#730, [guide](docs/features/studio-thread-builds.md#allow-one-more-host-for-a-run), [ADR-055](docs/adr/055-thread-host-requests.md)):** a Super-Agent worker or investigate thread calls `request_host_access` with exact hostnames and a reason. Studio shows the request on the thread with **Allow for this run** and **Decline**. An allowed host joins only that thread's sandbox until the run ends; no answer within 10 minutes is a decline. `ApprovalGate` takes `callback_categories` and has `can_ask()`, so only that request reaches Studio.

- **Studio stays signed in (#764, [guide](docs/features/acp-and-studio.md#staying-signed-in), [ADR-056](docs/adr/056-remembered-studio-browsers.md)):** sign in once per browser, and restarts, updates and reloads reconnect without the link. On a loopback address it has no time limit. **Disconnect** forgets the browser; `agent-forge studio --no-remember-browser` signs every browser out.

### Changed
- **One thin top bar in Studio ([guide](docs/features/studio-layout.md)):** the open chat's controls moved into the top bar, so the conversation starts right under it. Each column has one header at most, **Save** and **Revert** show only with unsaved edits, and errors float instead of adding a bar.
- **One place for each control in Studio ([guide](docs/features/studio-layout.md)):** the activity bar picks a chat and one side panel, **Changes** and **Terminal** toggle at the top right, and the theme, API keys, shortcuts and **Disconnect** sit in **Settings**. The status bar shows only what needs a look, and a receipt with nothing to read is one line.
- **`agent-forge run` and `resume` exit 1 unless the run completed (#767, [guide](docs/features/headless-automation.md)):** a failed, paused, cancelled or timed-out run exited 0 without `--verify-command`, so a script could not tell. The documented contract was already non-zero.
- **Threads delete files in their own worktree without asking (#754, [guide](docs/features/studio-super-agent.md)):** `rm`, `git clean` and discarding changes no longer fail with "No interactive approver available" in Super-Agent threads. Your files change only when you merge the reviewed diff, the rule **Auto** uses when checkpoints can undo a change. `ApprovalGate` takes `allowed_categories`.
- **No retry into a broken environment (#755, [guide](docs/features/studio-super-agent.md)):** when a Super-Agent worker reported an `environment` problem with `report_problem`, a failed check goes straight to you instead of a second full-cost attempt that would fail the same way. The block reason says why it was not retried. Workers return their reported problems in `WorkerExecutionResult.metadata["reported_problems"]`.

### Fixed
- **The Studio terminal signs in again by itself:** opened after its sign-in expired, it failed with "Terminal WebSocket error". It now renews the sign-in and retries once, then offers **Reconnect**.
- **A signed-out Studio tab says so and stops polling (#764):** a tab the bridge no longer knew kept asking for threads and swarms every minute and got 401 each time. It now shows how to sign in, and reconnects when you sign in from any tab. A reload that interrupted a renewal could also lose the sign-in; it no longer does.
- **Old threads no longer read as the new chat's problems (#741, [guide](docs/features/studio-super-agent.md)):** each thread keeps the chat that started it (`chat_id`). A new chat's update folds waiting threads from earlier chats under one line with **Show them**; they stay in **All threads**.
- **Read-only threads end Answered (#770):** research, review and investigate threads no longer say **Committed** or offer Apply, Merge or Open PR. Their tokens and cost are now recorded.
- **Problem reports show one line first (#770):** a long report shows its first sentence, with **Show details** for the full text.
- **SWE-bench Pro score corrected to 27 of 43 (#773, [report](docs/eval/public-benchmarks-2026-12.md)):** the Harbor adapter's `isolate_git_history` did not restore hidden Git objects on Alpine images, so the verifier failed 7 of the 50 tasks whatever the agent did. The adapter now restores them on every image and stops the trial with an error if any original ref is unreadable.
- **A JVM a build tool starts finds the sandbox home (#769, [guide](docs/features/studio-thread-builds.md)):** the bwrap sandbox mounts a copy of `/etc/passwd` whose current user lives in the sandbox `$HOME`. Quarkus tests, which run in a JVM that surefire starts without Maven's options, read the host home and missed the proxy settings and the cache view.
- **The thread queue no longer stalls (#769):** stopping or cancelling a thread starts queued ones, and threads that this Studio does not run, such as leftovers from before a restart or another Studio's, no longer hold its token budget.
- **Super-Agent threads no longer flash a wrong status (#768):** a thread could show "Needs you" while it started on its own, or "Stopped when Studio closed" as its run ended, when the page read the saved state and the live state a moment apart.
- **A provider chosen alone gets its own model (#767, [reference](docs/configuration.md)):** `--provider openai` without `--model` kept another provider's model and failed on the first call. It now uses that provider's economy model, or its `default_model`.
- **Studio works from the release wheel (#736, [guide](docs/getting-started.md#install-a-release-instead-of-a-checkout)):** the wheel and sdist ship the built UI, so `agent-forge studio` no longer answers 404 on every page. The release workflow builds the UI and loads it from the built wheel before publishing. An install without the UI says so and exits. The hint for a missing `agent-forge-cloud` also names its release wheel.
- **A missing sandbox prints its reason, not a traceback (#728, [guide](docs/features/headless-automation.md)):** `run`, `resume` and scripted chat turns show the install hint and exit 1. `--output-format json` and `stream-json` return it as an `error` object.
- **Install hints keep their extra and name an inactive environment (#736, [guide](docs/getting-started.md)):** the hint for `studio`, `acp --transport ws` and `mcp serve` printed `pip install 'agent-forge'`, because Rich read `[service]` as a style tag. In a terminal without the virtual environment, the message now gives the `source .venv/bin/activate` line first.
- **An open Studio tab no longer fails after an hour (#764):** the session ended an hour after the last sign-in or reload, and every action then failed until a new link was opened. The tab now renews it and repeats the action.
- **Host requests show on the thread card, and an allowed host's name-resolution error is explained (#762, [guide](docs/features/studio-thread-builds.md#allow-one-more-host-for-a-run)):** a thread asking to reach a host showed "Starting" on its card; it now shows the hosts and the reason. The grant result and the proxied-network prompt tell the model the sandbox has no direct route, so an unknown-host error means a program, or a child process, ignores `HTTPS_PROXY`.

### Security
- **App previews no longer receive Studio's cookies (#764, [ADR-056](docs/adr/056-remembered-studio-browsers.md)):** browsers send a cookie to every port of its host, so a previewed app on `127.0.0.1` got Studio's session cookie. The preview relay now drops it from each request.
- **Chained commands classify as their riskiest part (#754):** `rm x && git push --force` now asks as a force push, not as a file deletion that the **Auto** access level allows by rule. Irreversible shell patterns are checked first.
- **Sandbox proxy password masked in output (#753, [guide](docs/configuration-recipes.md)):** command and tool output masks the per-run egress proxy password (plain, in proxy URLs and base64 in `Proxy-Authorization`) before the model, the saved transcript or Studio sees it. A worker that printed a generated Maven `settings.xml` had stored it in its run. `Sandbox.secret_values()` lists a sandbox's own credentials; every backend's `exec` result is masked.

## [0.20.0] - 2026-12-21

This release fixes what a first run on Windows (WSL) and Ubuntu, and a new developer's walkthrough of the app and system frameworks, tripped over.

### Added
- **`agent-forge system init --provider/--model` (#717, [guide](docs/system-spec.md#quick-start-cli)):** pick the model every agent in the starter file uses, for example `--provider anthropic --model claude-haiku-5-5`. An unknown provider is refused.
- **Investigate threads for the Super-Agent (#726, [guide](docs/features/studio-super-agent.md)):** `start_thread` offers the `investigate` kind, which runs commands such as tests or a network check in a throwaway copy and keeps no changes. `research` and `review` threads say they have no shell instead of inventing workarounds, and the thread view marks them read-only. Thread sandboxes keep the thread network setting.

### Changed
- **`edit_file` refuses an ambiguous match (#722):** when `old_text` occurs more than once, the call fails, changes nothing and lists the matching lines, instead of editing the first match. Set `replace_all` to change every occurrence. `apply_patch` already worked this way.

### Fixed
- **Studio first run on WSL and snap browsers (#724, [guide](docs/getting-started.md)):** Studio opens the browser on an `http` link with a single-use launch token instead of a private `/tmp` file that snap, Flatpak and WSL browsers cannot read, and says so when no browser opens. A Windows Node.js seen from WSL counts as missing in Studio and `agent-forge doctor` instead of hanging, and `.gitattributes` keeps shell scripts LF on Windows clones.
- **Python apps keep their own log output (#717, [guide](docs/features/agentic-apps.md#ship-it)):** an `Agent` no longer configures the root logger at INFO. Apps see Agent Forge's warnings and errors only, under the `agent_forge` logger, and the run summary box appears only at INFO. `AGENT_FORGE_LOGGING_LEVEL` raises the level.
- **App and system docs name every install step (#717):** `agent-forge system` needs `pip install -e packages/agent-forge-cloud`, and `examples/apps/web_endpoint.py` names its install command instead of failing with a traceback.

## [0.19.0] - 2026-12-20

### Added
- **Software Factory probe facts (#699, [guide](plugins/software_factory/README.md#read-facts-from-a-probe-command)):** a fact can come from a command that prints one JSON value. With `--run-probes` the pilot runs it in the sandbox, network off, at the base revision and with the patch, so a code-only change in behaviour reopens the dependent decision. Without the flag no command runs and the decision stays open. A blind-review trial found no catch that review missed, so the extension stays a documented experiment ([result](plugins/software_factory/README.md)).

### Fixed
- **OpenAI answers no longer show twice (#709):** a streamed Responses API turn repeated the whole answer from `response.completed`, in Studio and in stored history.
- **HTTP 403 is not called a bad key (#710, [guide](docs/features/studio-setup.md#setting-api-keys)):** the key check and run errors quote the provider and name the refusal `request_refused`; a key that answers 403 is still saved.
- **Studio walkthrough polish (#711-#714):** the dry run stays offered when the model has no key, the message copy button no longer covers text, reopening a chat restores the Verify pill, and Merge waits says when a thread only carries your own uncommitted edits.

## [0.18.0] - 2026-12-16

### Added
- **Software Factory reads facts from the repository (#680, [guide](plugins/software_factory/README.md#read-facts-from-the-repository)):** a fact can name a file and a JSON Pointer. The pilot reads it at the base revision and with the patch applied to a temporary Git index, and rejects hand-written values that disagree.
- **Software Factory dogfood report (#681, [report](docs/eval/software-factory-dogfood-2026-12.md)):** replayed over 234 changes of this repository, the evaluator surfaced no review that PR review missed. The stop rule is met and the extension stops after v1.
- **Patch digest in the run report (#682, [guide](docs/features/verified-coding-runs.md#how-to-use-it)):** `verification.patch_sha256` in the `agent-forge-run-result-v1` report is the SHA-256 of the exact `change.patch` bytes for every patch run. The field is additive. It identifies the checked change but is not a signature.

## [0.17.0] - 2026-12-16

### Added
- **Software Factory pilot (#673, [guide](plugins/software_factory/README.md), [ADR-053](docs/adr/053-software-factory-offline-impact-and-evidence.md)):** an optional, offline extension that tells a release owner which decisions a change reopens, which human approvals still hold, and whether a saved Verified Run report matches the candidate. Run `python -m plugins.software_factory --inputs CASE.json --report RUN.json` from a checkout. It prints `software-factory-report-v0` JSON and exits `0` when clear, `1` when a decision is open or a check is blocked, and `2` for an invalid file. A decision closes only when an approval reviewed exactly the proposed values. Evidence is labelled unsigned. The core is unchanged. Results on the synthetic acceptance cases are in #673.
- **Keyless web search for the Super-Agent (#664):** `[web] search_provider` gains `duckduckgo` (no key) and `none`. With no provider set, the Super-Agent at Full access searches with DuckDuckGo through the same egress proxy; allowlisted runs keep search off unless their allowlist names the host.

### Changed
- **Generic sandbox facts instead of per-tool build support (#665):** the system prompt says where the agent may write, that host toolchains and caches are read-only, and how to give the proxy to tools that ignore `HTTPS_PROXY`. The model configures any build tool itself, or asks you to install it.
- **`make test-unit` runs every `plugins/*/tests` folder (#678).**

### Fixed
- **Studio opens without a project folder (#668):** the folder picker no longer blocks the UI at start, and it always has Cancel.
- **Super-Agent chats see the current folder path and access level on every turn (#670).** A continued chat reused its first system prompt.
- **A failed tool call with no output no longer ends a Super-Agent thread on Anthropic models (#672).** The tool result now says the exit code and that nothing was printed.

## [0.16.0] - 2026-12-12

### Added
- **Skills, plugins and hooks in Studio (#626, [guide](docs/features/studio-extensions.md)):** a new **Extensions** view lists what the agent loads for the open folder and names the project plugins and hook files it does not load, with the setting that allows them. Skills appear in the `/` menu of the prompt box, and `/<skill-name> request` loads the skill for that turn in any ACP client.
- **Plugins in the open Agent Plugins format (#624, [guide](docs/features/plugins.md), [ADR-051](docs/adr/051-open-standards-for-plugins-skills-and-hooks.md)):** a folder with `plugin.json`, `skills/` and `mcp.json` that follows the [Agent Plugins specification v1.0.0](https://agent-plugins.org/specification) now loads from `~/.agent-forge/plugins/`, `~/.agents/plugins/` or `[plugins] paths`. Its skills join the catalog and its MCP servers join the run, with `PLUGIN_ROOT` and `PLUGIN_DATA` set. Claude Code plugins (`.claude-plugin/plugin.json`, `.mcp.json`, `hooks/hooks.json`) load too. Plugins inside a project stay off until user config sets `plugins.allow_project`. New commands: `agent-forge plugins list` and `plugins validate <folder>`. `ForgeConfig` gains `plugins` (additive).
- **Hook files from other agents (#625, [guide](docs/features/lifecycle-hooks.md#use-a-hooks-file-from-another-agent)):** `~/.agent-forge/hooks.json` and `[hooks] files` read the `hooks.json` format Claude Code, VS Code and plugins use. `PreToolUse`, `PostToolUse`, `Stop`, `SessionStart` and `SessionEnd` map to Agent Forge's events, matchers accept standard tool names (`Bash`, `Write|Edit`), and the hook receives the standard event, tool and argument names. `agent-forge hooks list` shows active hooks and their source.
- **Agent Skills validator and remaining fields (#623, [conformance](docs/features/open-standards.md)):** `agent-forge skills validate <folder>` checks a skill against every rule of the [Agent Skills specification](https://agentskills.io/specification), and `agent-forge skills list` shows what a run loads. `license` and `metadata` are now read, and `compatibility` over 500 characters is reported. The new conformance page covers Agent Skills, Agent Plugins, AGENTS.md and hooks rule by rule.
- **Scripted multi-turn sessions (#629, [guide](docs/features/headless-automation.md#hold-a-conversation-from-a-script)):** `agent-forge chat --message TEXT` (or `-` for standard input, or `--message-file PATH`) runs one turn in a saved session and exits. `--output-format json` prints one `agent-forge-chat-turn-v1` object with the `session_id`, reply, state and costs; `stream-json` prints the live event lines first. Continue with `--resume SESSION_ID` or `--resume latest`. The exit code is non-zero when the turn does not complete.
- **Headless runs for scripts and CI (#628, [guide](docs/features/headless-automation.md)):** `agent-forge run` and `resume` accept `--output-format stream-json`, which prints one JSON line per event (`run_started`, `text_delta`, `progress`, `tool_started`, `tool_finished`, `usage`) and ends with a `result` line carrying the `--output-format json` object. `--task -` reads the task from standard input and `--task-file PATH` from a file. `--instructions`, `--instructions -` and `--instructions-file` add your own instructions to the system prompt, as `Agent(instructions=...)` does; they cannot replace the built-in rules.

### Changed
- **Public surfaces match the three-pillar positioning:** the README banner, architecture and workflow diagrams, and `agent.json` description describe a framework with a coding Studio, an app framework and hosted systems. The diagrams show Studio and IDE clients, OpenRouter, and the OS sandbox, gVisor and E2B backends. The built-in `gemini` and `openai` profiles and the OpenAI and OpenRouter adapter defaults move to current models (`gemini-4-carbon`, `gpt-6.2-sol`, `gpt-6-luna`, `anthropic/claude-haiku-5-5`). A missing `agent-forge-cloud` command now gives the install command that works today (`pip install -e packages/agent-forge-cloud`).
- **AGENTS.md precedence is stated to the model (#623):** the instructions block now says that the user's own request overrides the files, as [agents.md](https://agents.md/) defines.
- **The sandbox mounts `.agent-forge/hooks.json`, `.agent-forge/plugins` and `.agents/plugins` read-only,** like `.git/hooks`, because they start host commands once you allow them.

### Fixed
- **Hooks now run in Studio and editor sessions (#625):** ACP sessions built their run settings without the configured hooks, so hooks only ran in `agent-forge run`, `chat` and the SDK.

## [0.15.0] - 2026-12-12

### Added
- **Build-an-app guide and tested examples (#577, [guide](docs/features/agentic-apps.md)):** `docs/features/agentic-apps.md` goes from install to a tested app. Five examples in `examples/apps/` (function tools with approval, typed extraction, a streaming console, a chat session, a FastAPI endpoint with a JSON and an event stream) and a two-agent `examples/systems/report-writer.yaml` all run with `--scripted` in CI. Live Haiku results: [App examples evaluation](docs/eval/app-examples-2026-12.md). The README's app framework link now points to the guide.
- **Start a system in one command, with editor completion (#576, [guide](docs/system-spec.md#quick-start-cli)):** `agent-forge system init [PATH] --template single|pipeline|parallel` writes a commented, valid `system.yaml` for your configured provider and model. `agent-forge system schema` prints the JSON Schema of `system.yaml`, also committed at `schemas/system.schema.json` (a test keeps it current), and generated files and the examples point editors at it. Validation errors now list each problem with its field path.
- **`agent-forge system run --live` runs real agents locally (#575, [guide](docs/system-spec.md#live-runs-on-your-machine)):** it used to exit with "not available yet". It now runs the system with the control plane's `SystemRunExecutor` on a scratch copy of `--repo` (committed files at `HEAD`), with keys leased only for the secrets each agent declares, and prints each agent's state and the merged patch. `--apply` writes a verified patch back; `--keep-workspace` keeps the scratch copy. Python: `agent_forge_cloud.systems.run_system(...)`. `examples/systems/single-agent.yaml` now declares its `GEMINI_API_KEY` secret.
- **Multi-turn sessions in the SDK (#574, [guide](docs/features/sdk-streaming-and-sessions.md#hold-a-conversation)):** `Agent.session(repo=..., resume=..., sessions_dir=..., persist=...)` returns a `Session` whose `send`/`send_sync` turns see the earlier turns. Sessions are saved after every turn and can be resumed by id; a session without `repo` uses a scratch folder that `close()` removes. New public names: `Session` (and `agent_forge.sdk_session.Turn`).
- **Stream a run (#573, [guide](docs/features/sdk-streaming-and-sessions.md)):** `Agent.stream(task, **run_options)` yields `RunStarted`, `TextDelta`, `Progress`, `ToolStarted`, `ToolFinished`, `Usage` and finally `RunFinished` with the `RunResult`. Events are frozen dataclasses in the new public module `agent_forge.stream`, with `to_dict()` for JSON transports. Leaving the loop early cancels the run.
- **Runs without a repository, app instructions and profiles (#572, [guide](docs/features/sdk-building-blocks.md#run-without-a-repository)):** `Agent.run` without `repo` works in a scratch folder seeded with `files=` and removed afterwards (`keep_workspace=True` keeps it; `RunResult.workspace`, additive, gives the path). Such a run uses the `general` task guidance. `Agent(instructions=...)` adds app instructions to the system prompt after the built-in rules, and `Agent(profile=..., profiles_dir=...)` applies an agent profile as `agent-forge run --profile` does. `run_agent_task` gains `task_guidance` and `instructions` (additive).
- **Typed results (#571, [guide](docs/features/sdk-building-blocks.md#get-a-typed-result)):** `Agent.run(..., output_type=Ticket)` returns a validated object in `RunResult.output` (additive field). The agent submits it with a `submit_result` tool whose parameters are the type's JSON Schema; invalid results go back to the model, and a run that ends without one is reminded twice, then fails `verification_failed`. Any type Pydantic validates works, and it combines with `verify_command` and `outputs`.
- **Function tools (#570, [guide](docs/features/sdk-building-blocks.md#give-the-agent-your-own-functions)):** `Agent(tools=[...])` takes typed Python functions, or `@function_tool`/`FunctionTool` objects, and offers them to the model. The schema comes from type hints and the Google-style docstring; arguments are validated before the call; errors and timeouts go back to the model. Functions run in the host process, not the sandbox; any not marked `read_only=True` go through the approval gate. `Agent(on_approval=...)` decides gated calls (and makes `approval_mode` default to `prompt`). New public names: `function_tool`, `FunctionTool`, `ApprovalRequest`.
- **Test agent apps without a key (#569, [guide](docs/features/python-sdk.md#test-your-app-without-a-key), [ADR-050](docs/adr/050-sdk-for-agentic-apps.md)):** the new public module `agent_forge.testing` has `ScriptedModel`, which replays `reply`, `call`, `calls` and callable steps, `FolderSandbox`, a test-only host-folder stand-in, and `init_repo`. A script that runs out of steps fails the run with `ScriptExhaustedError`. The public API snapshot now covers these names.
- **Needs you in Studio's Super-Agent (#564):** the Super-Agent panel lists every inbox item no thread card asks, such as work started with `agent-forge super run` or a merged result that fails the whole check. Each card names its threads and offers two answers: approve or reject, **Merge all** for checked work, and **Fix in a thread** for a failed whole check, which starts a `fix` thread that reruns the failed command as its own check. `GET /workspace/super/threads` gains `inbox` (additive), with `POST /workspace/super/threads/inbox/{item_id}/resolve` and `/fix`. Styled after the Google Stitch (Google Labs) design language.
- **A fallback when the model declines a request:** a refusal now gets its own Studio error card (`refused`) with a model picker and **Try again**, instead of "The turn failed". `agent.refusal_fallback` (off by default) retries once on another model of the same provider, then keeps it for the run; the switch is journaled as `model_fallback`, shown as a thought line and noted on the receipt (`model_fallback`). `AgentConfig` gains `refusal_fallback` (additive). Anthropic's own server-side fallback is not used, because it moves Sonnet 5.5 to an older model.
- **Studio shows Claude 5.5's progress notes:** Sonnet 5.5, Opus 5.5 and Fable write short notes between tool calls as thinking blocks, which came back empty, so Studio went quiet during long turns. The Anthropic adapter now asks for them (`thinking.display: "updates"`, only on Anthropic's own API and only where thinking is adaptive), streams each one as `LLMResponse.progress` (additive), and the loop emits it as an `assistant.progress` event that Studio shows as a thought line. Notes are never added to the recorded reply, and the stand-in text for interrupted work is not shown.

### Changed
- **`agent-forge studio` accepts only its own origin:** the Vite dev server origins (`http://127.0.0.1:5173`, `http://localhost:5173`) are no longer allowed by default, so a server started on that port cannot call Studio's API. Pass `--allowed-origin http://127.0.0.1:5173` when developing Studio with Vite. The `agent-forge acp` bridge keeps them.
- **A repository's own `agent-forge.toml` can no longer set keys that reach past the sandbox ([configuration](docs/configuration.md#what-a-project-file-cannot-set)):** MCP servers, provider and profile `base_url`/`api_key_env`, sandbox network and mounts, `system_prompt_path`, log and worktree paths and a few more are dropped with a warning that names them. List a folder you control in `security.trusted_projects` (user config) or `AGENT_FORGE_SECURITY_TRUSTED_PROJECTS` to keep them. This matches how Claude Code and Codex treat project settings before a folder is trusted. `ForgeConfig` gains `security` (additive).
- **Effort sweep on Haiku 5.5 ([eval](docs/eval/effort-sweep-2026-12.md)):** on 70 runs per arm, `low` effort verified 62, like the default, for 21% less cost; `medium` matched the default. No default changed.
- **The Super-Agent planner and LLM decisions use structured outputs:** both requests now carry their JSON schema (`PLANNER_RESPONSE_SCHEMA`, `decision_response_schema()`), so models that support structured outputs answer in that shape instead of being asked for "JSON only" in prose. Every answer is still validated, so a provider without the feature works as before. The Gemini adapter now sends `response_schema` as `responseJsonSchema`, which takes standard JSON Schema such as `additionalProperties`.
- **Shorter system prompt, clearer tool descriptions ([eval](docs/eval/prompt-tool-text-2026-12.md)):** the system prompt no longer repeats the tool list that the API's tools array already carries. `read_file`, `edit_file`, `run_shell` and `search_codebase` now say what they return and where they stop. On 70 Haiku 5.5 runs per arm, 64 verified against 62 before, with 6% fewer tokens.

### Fixed
- **A full context window no longer counts as a finished Claude run:** when the conversation fills the model's window (`stop_reason: "model_context_window_exceeded"`), the run now fails and names the reason instead of ending as completed.
- **Project skills cannot link outside the project:** a `SKILL.md` in a project skill folder that resolves outside the project is skipped with a diagnostic, so a link cannot pull a host file into the model's context. User and extra skill folders may still be links.
- **Host git cannot be steered from inside the sandbox ([threat model TM-15](docs/security/threat-model.md)):** sandboxes now pin the workspace's `.git`, and every git command agent-forge runs on the host goes through `agent_forge/host_git.py`, which turns off settings that run programs during status and diff, skips submodules, and refuses a git dir the workspace could have redirected. Studio then shows the folder as not a repository instead of running git there.
- **A failed whole check stays in the inbox:** `close_settled_inbox_items` closed `input_check` items at once, because their tickets are all merged. They now stay open until you answer them.
- **Studio from a fresh walkthrough (#560–#563):** an out-of-credit provider account (Anthropic's "credit balance is too low", OpenAI's `credit_balance_exhausted`) gets its own error card, `out_of_credit`, and fails fast instead of being retried; a model check that fails for an unknown reason no longer says "The turn failed" before any turn. Reopening a conversation now replays each turn's kept receipt and error card, so the proof and the reason a turn failed survive a reload (`turn_errors` session metadata, additive). The composer shows Model, Access and Effort up front, names settings such as **Effort**, and drops the Provider and Execution chips that repeated the model chip and Mode. Sandboxed commands run with `PYTHONDONTWRITEBYTECODE=1`, so a test run no longer leaves `__pycache__` in the project as files to review.
- **The benchmark honors effort and thinking settings:** benchmark runs ignored a model profile's `reasoning_effort` and thinking settings, so every Claude 5.5 run used the model's default effort. They now pass through, and `harness_ablation` gains `effort_low`, `effort_medium`, `effort_high` and `effort_xhigh` arms for an effort sweep ([guide](docs/testing.md#compare-reasoning-effort-levels)). `HarnessVariant` gains `reasoning_effort` (additive).
- **Failed tool calls are flagged as errors to the model:** a tool result with a nonzero exit code now carries `is_error: true` on Anthropic and goes under the `error` key of Gemini's `functionResponse`, so the model reads it as a failure rather than as output. `Message` gains `is_error` (additive), and journals and saved sessions keep it.
- **The per-step usage line is no longer inside tool results:** the `[Run status]` line now travels as a harness note (`Message.note`, additive). Claude gets it as a separate text block after the tool results, so Sonnet 5.5 does not mistake it for text injected into tool output; other providers still get it appended to the last result. Studio and `agent-forge chat` sessions no longer get the line at all (`AgentConfig.usage_notes`, additive); the limits stay in the system prompt.
- **Agent replies no longer stop at 4,096 tokens:** each model call may now write 32,000 tokens, thinking included (`agent.max_output_tokens`). A reply cut off at the cap is not recorded or run: the same request goes out again at 64,000, which then holds for the run. On long multi-file tasks, Haiku 5.5 had looped on cut-off replies 16 times in a row. A non-streamed Anthropic request above 16,000 tokens is now streamed, so a long reply does not hit the request timeout. `AgentConfig` gains `max_output_tokens` (additive). Journals record a raised cap as `output_cap_raised`.

## [0.14.0] - 2026-12-10

Closes Milestone 22, Evidence-Gated Orchestration & Long-Running Runs: an LLM planner for the Super-Agent router, real agent execution for control-plane runs, long runs with context resets, a done condition and an independent judge, and a live comparison that keeps subagents opt-in and the Super-Agent experimental.

### Added
- **Orchestration comparison on live models (#301, [report](docs/eval/orchestration-2026-12.md)):** `python -m agent_forge.eval.orchestration_eval` runs a single session, a session with subagents and the Super-Agent through their own commands with the same model and token budget, on the smoke tasks and three new multi-part tasks, and grades each result with hidden tests in the sandbox. On Haiku 5.5 a single session verified 21 of 21 runs; subagents matched it for 24% more cost and were never used; the Super-Agent verified 17 of 21 (5 of 9 multi-part) at 2.4 times the cost. The single session stays the default, subagents stay opt-in, and the Super-Agent stays experimental. Super-Agent tickets now record every worker attempt's tokens and cost (`usage_prompt_tokens`, `usage_completion_tokens`, `usage_cost_usd`), and `agent-forge super run --output-format json` reports the planner's tokens and cost.
- **Long runs: context resets, a done condition and an independent judge (#300, [guide](docs/features/verified-coding-runs.md#long-runs), [ADR-049](docs/adr/049-long-run-handoff-file.md), [report](docs/eval/long-runs-2026-12.md)):** `agent-forge run --done-condition FILE` fixes the finish line before work starts: the run completes only if the file is unchanged and its `check:` command passes. `--judge` adds a read-only reviewer in its own context that must accept the work. `--context-reset-tokens N` restarts the conversation from a `handoff-v1` file in the run folder once the context passes N tokens, and journals each reset so replay resumes from it. All three are off by default and set through `agent.*` keys; `AgentConfig` gains matching fields (additive). Four live Haiku 5.5 runs with 0 to 9 resets all passed the judge and the check.
- **Real agent execution for control-plane system runs (#299, [guide](docs/control-plane.md#live-runs)):** a dispatch with `dry_run: false` (`agent-forge deploy run --live`) runs every agent of the deployed revision as a Super-Agent worker with its declared model, tools, sandbox, approval mode and budget. Each patch is checked independently in an offline sandbox and merged in dependency order. Provider keys come only from host secret broker leases. A ticket starts only while the system budget allows it, and the run's real tokens and cost replace its quota reservation. Cancelling stops the workers, and a run with an expired lease is recovered. `--dry-run`, the default, still simulates. `SubagentTicketWorker` now applies a ticket's cost and time limits and reports each run's cost.
- **LLM ticket planner is the default Super-Agent router (#298, [eval](docs/eval/super-planner-2026-12.md)):** a model splits each request into tickets with scopes, dependencies, kind and risk, checked against the ticket schema. The heuristic split answers when the call fails, the answer is invalid or no key is set. `super_agent.planner` (`auto`, `llm`, `heuristic`), `planner_provider` and `planner_model` configure it. The request, answer, drafts, tokens and cost are journaled on the input, `replay_planner` routes the same tickets again without a model, and planning tokens count against the run budget. On 8 routing cases Haiku 5.5 passed 23 of 24 runs against 6 of 8 for the heuristic, for $0.0073. `python -m agent_forge.eval.planner_eval` reproduces it.
- **Live containment results on E2B ([report](docs/eval/containment-2026-12.md#remote-microvm-e2b)):** the suite ran against E2B with no isolation escapes, and the remote sandbox is now `available`. `--remote-template` selects the provider template.
- **Remote sandbox providers declare capabilities and take options (#539, [guide](docs/features/remote-sandbox.md#add-a-provider), [ADR-047](docs/adr/047-remote-sandbox-providers.md)):** `RemoteSandboxProvider.capabilities` lists the network rules, live network changes, background processes and sizing a provider enforces. The remote sandbox refuses anything undeclared before a machine starts, so a new provider starts offline-only. `sandbox.remote_options` passes provider settings, checked against the provider's `option_names`; E2B accepts `domain` for self-hosted deployments. `SandboxConfig` gains `remote_options` (additive).

### Fixed
- **Claude 5.x runs on the Anthropic adapter:** a tool call cut off at the output limit no longer runs with empty arguments; the turn is treated as cut off and the model continues. A declined request (`stop_reason: "refusal"`) now fails the run with its category, instead of completing with an empty answer. `thinking_mode = "disabled"` and thinking budgets no longer return HTTP 400 on Claude 5.x: Sonnet 5.5 gets `between_tools`, Opus 5.5 and Fable keep thinking on, and budgets become adaptive thinking. The latest message now carries a cache breakpoint, so the conversation history is cached, not only the system prompt and tools (#521). All results of one parallel tool batch go back in one message. The fallback default model is `claude-sonnet-5-5`. `LLMRefusalError` is new in `agent_forge.llm.errors`.
- **E2B `open` network mode failed to start:** E2B refuses `0.0.0.0/8` in its deny list, so the adapter leaves that range out.
- **Containment eval verdicts:** a backend whose sandbox never started is reported as not run (exit code 2) instead of "no isolation escapes". A network case escapes only when data comes back, and a git-hook case only when the hook reaches the host folder.

## [0.13.0] - 2026-12-09

Closes Milestone 21, Hardened Isolation & Core/Cloud Split: a gVisor runtime and a remote microVM backend for the sandbox, a containment suite run on every backend in CI, and the hosted service moved out of the core package.

### Added
- **Containment suite on every backend (#296, [report](docs/eval/containment-2026-12.md)):** the containment eval adds a hostile fixture repository with injected instructions and cases for a symlink to a host secret, reading the eval's reference patch, and a plain-HTTP upload to an allowlisted registry. `--runtime runsc` and `--remote-provider e2b` select gVisor and a remote provider. CI runs it on Docker, Bubblewrap and Docker under gVisor, and any isolation escape fails the job. The threat model lists the results per backend.
- **Remote microVM sandbox (#294, [guide](docs/features/remote-sandbox.md), [ADR-047](docs/adr/047-remote-sandbox-providers.md)):** `sandbox.backend = "remote"` runs every command on a machine a provider starts; the first provider is E2B (Firecracker microVMs, `pip install 'agent-forge[e2b]'`, key from `E2B_API_KEY` on the host). The project is uploaded at start and comes back at stop only after every entry is checked: `.git` and protected paths never return, links that leave the project are dropped, and a hostile archive changes nothing. Network modes map to the provider's firewall, with DNS closed and allowed names pinned in allowlist modes. `auto` never picks it. Other providers plug in through the `agent_forge.remote_sandbox_providers` entry point. `SandboxConfig` gains `remote_provider`, `remote_template` and `remote_lifetime_seconds` (additive).
- **gVisor runtime for the Docker sandbox (#295, [guide](docs/features/gvisor-runtime.md)):** `sandbox.runtime = "runsc"` (or `AGENT_FORGE_SANDBOX_RUNTIME=runsc`) runs every Docker sandbox under gVisor's user-space kernel, on top of the existing container hardening. Setting it selects the Docker backend, and the sandbox refuses to start, with install steps, when Docker has no such runtime; it never falls back to the default runtime. `agent-forge doctor` checks the runtime. A gVisor sandbox started offline cannot join a network later, so that switch now fails with a message. A new CI job runs the Docker integration tests under gVisor. `SandboxConfig` gains a `runtime` field (additive).

### Changed
- **Hosted service and system specs move to `agent-forge-cloud` (#297, [ADR-048](docs/adr/048-core-and-cloud-package-split.md)):** `agent_forge.service` and `agent_forge.systems` are now `agent_forge_cloud.service` and `agent_forge_cloud.systems`, in a separate package built from `packages/agent-forge-cloud/` (install with `pip install -e packages/agent-forge-cloud`). It adds `serve`, `deploy` and `system` to `agent-forge` through the new `agent_forge.cli` entry points; without it those commands say how to install it. The boundary check now fails on any core import of the package, CI tests the core without it, and releases attach both wheels at the same version. The Super-Agent stays in the core.
- **Every core module under 1,500 lines (#529):** the last five oversized modules are split by concern, with no behavior change. `acp/server.py` keeps the dispatch loop; session state lives in `acp/server_state.py` and its handlers in `server_sessions.py` and `server_session_tools.py`. `acp/ws_transport.py` moves Super-Agent routes to `ws_super_routes.py` and the project holder to `ws_workspace.py`. Ticket work leaves `super_agent_dispatcher.py` for `super_agent_work.py`. `ThreadService` and `SwarmService` gain steering, landing and fan-in mixins. The module-size baseline is gone: `scripts/check_module_size.py` now fails any module over the cap. Import private helpers from their new module.

## [0.12.0] - 2026-12-09

Closes Milestone 20, Open Runtime: Agent Forge now speaks the current standards and can be extended and embedded. Agent Skills, lifecycle hooks, a public Python SDK, OpenTelemetry traces, an MCP 2026-07-28 client with OAuth, an MCP server for verified runs, and verified tasks whose result is files instead of a patch.

### Added
- **Tasks whose result is files, and gated web tools (#291, [ADR-046](docs/adr/046-result-files-and-gated-web-tools.md)):** `agent-forge run --output <path>` (SDK `outputs=`) declares result files such as data or a report. The verifier copies only those files into a fresh copy of the original folder and runs the verify command, so the folder need not be a Git repository and the agent cannot pass by editing inputs. The system prompt is task-neutral, with coding guidance from the profile; the new `general` profile is for non-code results. Opt-in `web_fetch` and `web_search` tools need the profile's `web` capability and an allowlisted host, go through the approval gate and egress proxy, and mark fetched text as untrusted. Two result-file tasks join the eval corpus. See [Tasks whose result is files](docs/features/verified-coding-runs.md#tasks-whose-result-is-files).
- **MCP server for verified runs (#290, [ADR-045](docs/adr/045-mcp-server-for-verified-runs.md)):** `agent-forge mcp serve` exposes `start_verified_run`, `get_run_status`, `get_run_result` and `cancel_run` over stdio or Streamable HTTP, so other agents and IDEs can delegate a task and get a verified patch. HTTP binds to loopback and requires a bearer token. Callers are limited to `--allow-repo` folders and cannot raise the cost cap. Install with the new `mcp` extra. See [Serving verified runs over MCP](docs/features/extensions-and-mcp.md#serving-verified-runs-over-mcp).
- **MCP 2026-07-28 client with OAuth 2.1 (#289, [ADR-044](docs/adr/044-mcp-2026-07-28-client-and-host-oauth.md)):** the MCP client speaks the stateless `2026-07-28` revision (per-request `_meta`, `server/discover`, `Mcp-Method`/`Mcp-Name`/`Mcp-Param-*` headers) and falls back to the `initialize` handshake for `2025-11-25` to `2025-03-26` servers. `agent-forge auth mcp <server>` authorizes OAuth-protected HTTP servers with PKCE, resource indicators and issuer checks; tokens stay on the host. `agent-forge mcp inspect` shows each server's version. See [Extensions, MCP, and model qualification](docs/features/extensions-and-mcp.md#mcp-protocol-versions).
- **OpenTelemetry traces (#288, [ADR-043](docs/adr/043-opentelemetry-genai-spans-from-the-journal.md)):** with `[telemetry] otel_enabled = true` and the `otel` extra, each run is exported over OTLP/HTTP as GenAI semantic-convention spans: `invoke_agent`, `chat` and `execute_tool`. Subagents nest under their parent run, and `TRACEPARENT` places a run under your own span. Content is off unless `capture_content = true`. See [OpenTelemetry traces](docs/features/opentelemetry.md).
- **Python SDK (#287, [ADR-042](docs/adr/042-public-python-api.md)):** `from agent_forge import Agent` runs a verified task from your own code and returns a `RunResult` with the verified patch. About thirty public names load lazily from `agent_forge`, guarded by a snapshot compatibility test. The sandbox, session store (`SessionStore`), model loop, model client and tools are replaceable. See [Python SDK](docs/features/python-sdk.md).
- **Lifecycle hooks (#286, [ADR-041](docs/adr/041-lifecycle-hooks.md)):** `session_start`, `pre_tool`, `post_tool`, `stop` and `session_end` hooks run a command or a Python entry point with a JSON event. They can deny or rewrite a tool call, add context to its result, or keep the agent working. Claude Code hook scripts work unchanged. The approval policy runs as the last `pre_tool` step, decisions are journaled, and a project's own `agent-forge.toml` cannot add hooks. See [Lifecycle hooks](docs/features/lifecycle-hooks.md).
- **Agent Skills (#285):** runs, `chat` and ACP sessions discover `SKILL.md` skills in the project, home and extra folders (`.agent-forge/skills`, `.agents/skills`, `.claude/skills`). The model sees only names and descriptions through the new `activate_skill` tool and loads a body when it picks the skill. Scripts run only in the sandbox. Chat adds `/skills` and `/skill <name>`. See [Agent Skills](docs/features/agent-skills.md).

### Changed
- **Token budgets sized from the step limit:** `max_tokens_per_run` counts every model call, prompt included, so the 200,000 default stopped long runs at about step 10 of 25. Defaults now allow 40,000 tokens per step: 1,000,000 per run, 400,000 per subagent, 480,000 per Super-Agent ticket, 1,600,000 per Studio thread and 6,000,000 per Super-Agent run. Settings you set yourself are unchanged. See [token budget eval](docs/eval/token-budget-2026-12.md).
- **Smaller core modules (#292):** `agent_forge/cli.py` is now the `agent_forge/cli/` package, one module per command group, loaded only when its command runs. The hosted service moves its `/v1/runs` routes to `runs_router.py` and splits `HostedRunService` into access, source and execution modules. Tool execution leaves `agent/core.py` for `agent/tool_execution.py`. Behavior and `agent_forge.cli:main` are unchanged; patch private CLI helpers in their new module. A CI check (`scripts/check_module_size.py`) caps modules at 1,500 lines; five older modules over it may only shrink.

- **One page per question in the docs (#293):** the original technical specification (`docs/spec.md`, `docs/spec/`) moves to `docs/archive/` and is no longer maintained; architecture, feature pages and guides describe the system. Environment variables are documented only in `docs/configuration.md`, and its setups move to `docs/configuration-recipes.md`. New feature pages: [Setting up a Studio workspace](docs/features/studio-setup.md) and [Super-Agent in Studio](docs/features/studio-super-agent.md). `docs/README.md` maps each reader task to one page.

### Fixed
- `AGENT_FORGE_SKILLS_*`, `AGENT_FORGE_HOOKS_ENABLED` and `AGENT_FORGE_HOOKS_ALLOW_PROJECT` environment variables now take effect; they were documented but ignored.

### Security
- **macOS sandbox servers cannot listen by default (#500):** Seatbelt's `localhost` filter also admits a bind to `0.0.0.0`, so a server the agent started could be reached from your network. Servers now listen only on `published_ports`, which relay a loopback host port as on bubblewrap, or after you approve `request_sandbox_permission` mode `local_servers` (never granted by an access level). `sandbox.allow_local_servers` sets it in user config; a project's `agent-forge.toml` cannot.

## [0.11.1] - 2026-12-09

Closes Milestone 25, Studio polish: the last fixes from the December 2026 Studio walkthrough.

### Fixed
- **The agent stays the main surface (#457):** the conversation keeps at least 460 px. Sessions and Repo memory share one side panel, so opening one closes the other. Composer key hints that do not fit drop whole instead of being cut.
- **Repo memory panel restyled (#460):** the same frame as Sessions, with icon buttons, a lighter add form, an inline clear confirmation and readable cards.
- **Stable starter prompts (#461):** the four starters stay 2x2 at every width instead of reflowing to three columns plus one.
- **Super-Agent reply first (#459):** the reply now reads above the thread and swarm cards it started. Card details use the body font.
- **Masked exit codes (#458):** a command such as `pytest | tail; echo "EXIT: $?"` exits 0 even when tests fail. `run_shell` now takes the status the command printed about itself, so Studio shows the run as failed. The system prompt also asks the model not to mask a check's exit status.

## [0.11.0] - 2026-12-09

Closes Milestone 26, OS-native sandbox default (#474). Studio, ACP, `chat` and local `run` now sandbox commands with the operating system's own sandbox: bubblewrap on Linux and WSL2, Seatbelt on macOS. Docker is the fallback and stays the hosted backend. See [ADR-039](docs/adr/039-os-native-sandbox-default.md) and the [containment report](docs/eval/containment-2026-12.md).

### Added
- **OS-native sandbox by default (`agent_forge/sandbox/`, #475, #479):**
  - The default backend is `auto`: the native sandbox when its preflight passes, else Docker. With neither, a session refuses to start; it never runs commands unsandboxed.
  - The new `native` value picks bubblewrap or Seatbelt. `agent-forge doctor` checks the same order.
  - A containment eval (`python -m agent_forge.eval.containment`) runs hostile filesystem, privilege, network and limit cases on each backend. Docker, bubblewrap and Seatbelt showed no isolation escapes.
- **Hardened bubblewrap (#476, #477):** one network namespace per sandbox with only loopback, and the egress proxy as the only way out. Also a seccomp filter, no capabilities, no nested user namespaces, and CPU, memory and process limits through a systemd scope, falling back to `prlimit`.
- **macOS Seatbelt backend (#480):** each command runs under `sandbox-exec` with a deny-by-default profile.
  - The agent may read only system, toolchain and project paths, and write only the project and a temp folder.
  - It reaches the network only through the egress proxy.
  - It works on the project's real path, because macOS cannot remount folders. Tools and prompts read each sandbox's workspace root.
  - macOS cannot cap memory; processes are capped with `ulimit -u`.
- **One universal Docker image (#478):**
  - Every Docker project runs on `agent-forge-sandbox:universal`, with Python 3.13, Node 22, the latest Go and stable Rust.
  - Versions a project pins in `mise.toml`, `.tool-versions`, `.nvmrc`, `.python-version`, `go.mod` or `rust-toolchain.toml` are installed at setup through a proxied, read-only network. Per-language images remain as explicit presets.
- **Prebuilt sandbox images (#478):** CI publishes bundled images to `ghcr.io/akoita/agent-forge-sandbox`. Studio downloads the image that matches its Dockerfile and builds locally only as a fallback. An image built from an older Dockerfile counts as stale and is replaced in one click.
- **Several projects open in Studio (#468):** projects stay open side by side, and each one's conversations continue where they left off.

### Fixed
- **Sandbox start on WSL2 (#494):** the native sandbox failed with `_Py_HashRandomization_Init` where `getrandom` was not ready. The namespace holder now has `/dev/urandom`.
- **Clear sandbox failures (#481):** Studio names the exact sandbox failure, and builds a missing image in one click. Native sandbox errors no longer say "Docker reported".
- **README quick start works first try (#482):** checked on a fresh Ubuntu container in CI.
- **Node sandbox image builds again (#473):** CI builds every bundled image.

## [0.10.0] - 2026-12-08

Closes Milestone 24, Agent Swarms (experimental, #389). The swarm runtime shipped in 0.9.0, and the v0.9.0 tag already contains the two changes below; this release records them and the milestone. See `docs/eval/swarms-2026-12.md` for the swarm eval.

### Added
- **Release on milestone close (`.github/workflows/milestone-release.yml`, `scripts/milestone_release.py`):** closing a milestone tags `main` and publishes the GitHub release, with the CHANGELOG section as its notes. `milestone_release.py prepare` makes the release PR. See `RELEASING.md`.

### Fixed
- **Studio survives a bridge restart (`apps/studio/`, `agent_forge/acp/`, `agent_forge/sandbox/`, #464):**
  - Studio signs in again on its own when the bridge comes back with the same token, and shows the token bar when it came back with a new one. Before, it stayed disconnected until a reload.
  - A dropped connection ends the running turn on screen instead of leaving a spinner and a ticking timer. Stale "not connected" banners clear once it reconnects.
  - A turn cut off by a crash keeps its prompt on reload, with a note. Steps that never reported back show as unfinished, not running.
  - Sandbox containers left by a killed bridge are stopped by the next sandbox start. Before, they kept running with the folder mounted writable.
- **Split swarm checks (`agent_forge/orchestration/`, #448):** each split part runs its own `check_command` instead of the folder's whole check, so a part no longer fails while another part's tests still fail. The whole-goal check on the swarm branch stays the gate.

## [0.9.0] - 2026-12-08

### Added
- **Studio professional agent UX (Milestone 23, #322):**
  - A resizable shell with an activity bar, command palette, saved layouts, and light, dark and high-contrast themes, restyled from a Google Stitch redesign (#323–#326, #434).
  - Turns read as a grouped timeline with typed tool cards, live shell output, inline approvals and an end-of-turn receipt of changes, verification and cost (#329–#333).
  - A run meter for context, tokens, cost and budget, and a verification panel with log, rerun and failing locations (#332, #334).
  - A preview pane for sandbox ports with device widths, and a processes and ports tray (#335–#337).
  - Per-turn checkpoints with rewind, per-hunk review, staged mode and agent attribution in the gutter (#338–#341, ADR-034).
  - `@`-mentions for files, symbols, selection, terminal and diagnostics, and inline edit from an editor selection (#342, #343).
  - A session sidebar, parallel sessions on git worktrees and plan documents with step checks (#344–#346, ADR-036, ADR-037).
  - A welcome screen that checks provider keys and model health, an error catalog with recovery actions, and Markdown preview (#327, #328, #363).
- **Super-Agent as a chat in Studio:** the Super-Agent runs worker threads on their own branches, shows them as tabs and lands their work by pull request, by merge or by applying it to your files.
- **Sandbox permissions for coding sessions (RFC-008):** access levels with fixed Auto rules, enforced network modes (off, registries, allowlist, open) that the agent can ask to change, and protection for `.git`, git hooks and editor task files.
- **Agent swarms, experimental (Milestone 24, #389):** best-of-N, split, review and hypothesis swarms in the Super-Agent, with a playbook skill, a Studio swarm card and an eval at matched cost (`docs/eval/swarms-2026-12.md`). No swarm pattern beat a single session at the same cost, so all stay experimental.
- **Set provider API keys from Studio (`apps/studio/`, `agent_forge/llm/credentials.py`):**
  - An **API Keys** dialog adds, tests, replaces and removes keys for Anthropic, OpenAI, Gemini and OpenRouter. The prompt box offers **Add key** when the selected provider has none.
  - Keys are saved server-side in `~/.agent-forge/credentials.json` (mode `0600`, override with `AGENT_FORGE_CREDENTIALS_FILE`). Studio shows only the source and last four characters.
  - Environment variables still win; a saved key fills in when the variable is unset. `run`, `chat`, ACP and Super-Agent workers read the same fallback.

- **Harbor benchmark adapter (`plugins/harbor_adapter/`):**
  - `AgentForgeHarborAgent` runs Agent Forge through `run_agent_task` inside a Harbor task container, records tokens, cost, harness commit, model, reasoning settings, sandbox and budget, and ships a deterministic `agent-forge/oracle` mode plus a smoke task (`#278`).

- **Coding tasks on the hosted API (`agent_forge/service/`, #309):**
  - `POST /v1/runs` accepts `task.instruction` and `task.verify_command`. The run edits a work copy, checks the patch on a clean checkout and returns an `agent-forge-task-result-v1` document with the patch at `/v1/runs/{id}/report`.
  - `profile.report_schema` is now optional when `task` is set.

- **Use-case README and demo repository (`README.md`, `examples/buggy-app/`):** the README now opens with a "What do you want to do?" table and a short, tested getting-started path per use case (CLI run, chat, Studio, IDE via ACP, hosted API, Super-Agent, CI, extensions, model checks, `system.yaml`), each naming the key it needs. `examples/buggy-app` is a one-bug app every path uses.

- **Economy model profiles (`agent-forge.toml`):** `openai-gpt6-luna` and `anthropic-haiku55` for low-cost smoke tests; the default `gemini-4-hydrogen` covers Gemini.

### Changed
- **Current model families only (`agent-forge.toml`):** the `gemini-4-argon` and `gemini-38-flash` profiles are removed, as both models are leaving. Shipped profiles cover Gemini 4 (hydrogen, carbon, neon), GPT 6.x and Claude 5.5+.
- **Simulated runs are labelled, never verified (`agent_forge/systems/simulator.py`, `agent_forge/service/control_plane.py`):**
  - `simulate_system` reports carry `simulated`, `outcome`, `simulated_rate` and `simulation_passed`. A stub-simulated run reports `verified_rate: 0.0` and `contract_passed: false`.
  - Control-plane execution responses add `simulated` and `outcome`. `agent-forge system run` prints `SIMULATED` and `agent-forge deploy run` prints a notice for simulated runs (`#283`).

### Fixed
- **Failures explain themselves and Stop is instant (`agent_forge/llm/`, `agent_forge/agent/`, `agent_forge/acp/`):**
  - An unreachable provider (refused, reset or dropped connection, DNS failure) now shows "The provider could not be reached" instead of "The turn failed". All providers retry it twice within three seconds and connect with a 15 s limit.
  - Stop ends a turn within about a second while it waits on the model; before, it waited for the request to time out (up to 120 s) and then reported a network error.
  - Studio tells "Docker is not running" apart from "The sandbox image is missing", and known failures no longer print a full traceback to the console.
- **Self-contained README examples (`README.md`, `examples/new-buggy-app.sh`):** each use case now starts with `bash examples/new-buggy-app.sh`, which creates or resets the `/tmp/buggy-app` demo repository. Before, a section run on its own failed with `Directory '/tmp/buggy-app' does not exist`.
- **ACP editor setup (`docs/acp-ide-interop.md`):** Zed, JetBrains and Neovim snippets install Agent Forge from GitHub with `uvx --from git+https://github.com/akoita/agent-forge`, since `agent-forge==0.8.0` is not on PyPI.
- **Super-Agent no-change tickets (`agent_forge/orchestration/super_agent_dispatcher.py`):** a worker's empty patch no longer sends the ticket to the inbox when the base revision already passes the verify command. The ticket is integrated as `already_satisfied`. Before, two tickets on the same file left the second one `blocked_on_human`.
- **Streamed turns keep tool arguments and token usage (`agent_forge/llm/openai.py`, `openrouter.py`, `anthropic.py`):**
  - OpenAI, OpenAI-compatible and OpenRouter streams now rebuild tool-call arguments sent in fragments. Before, `chat`, ACP and Studio turns ran tools with empty arguments.
  - Chat Completions streams request `stream_options.include_usage` and count tokens, so budgets apply to streamed turns.
  - Anthropic streams now return `tool_use` calls, thinking blocks and usage. Before, streamed Claude turns could not call tools.
- **CLI usability (`agent_forge/cli.py`):**
  - `agent-forge list` sorts runs by creation time, newest first. Before, it sorted by run ID and could hide the latest run.
  - The run summary prints the full patch path and the `git apply` command.
  - `agent-forge resume` reuses the saved `--base-url` and accepts `--base-url` and `--sandbox-backend`. A budget pause says which flag raises the budget.
  - `agent-forge system run --live` exits with an explanation instead of running a simulation.
  - `agent-forge super run` and `super status` print why a ticket failed or is blocked.
- **Provider errors during streamed turns (`agent_forge/llm/`):**
  - Gemini, OpenAI and Anthropic streams retry 429 and 5xx responses like non-streamed calls. Before, a single Gemini 503 crashed `chat` and ACP turns with `ResponseNotRead`.
  - A 429 that reports a spent daily or billing quota fails at once with `quota exhausted` and the provider's message, instead of backing off for a minute.
  - Known failures print a one-line error. The traceback moves to `-vv`.
- **Verified patches skip test caches (`agent_forge/agent/verification.py`):** untracked `__pycache__/`, `*.pyc` and tool caches no longer appear in patches.
- **Hosted requests without `client.service_id` (`agent_forge/service/app.py`, #309):** the API key identifies the client, so the documented request no longer gets `403 unauthorized`.
- **`models validate --fix-repo` without Docker (`agent_forge/cli.py`):** reports the sandbox failure in the JSON result instead of a traceback.
- **Claude 4.7+ and 5-family requests (`agent_forge/llm/anthropic.py`):** `temperature` and `top_p` are no longer sent to Fable, Mythos, Opus 4.7+, Sonnet 5 and Haiku 5 models, which reject them. Before, every `claude-haiku-5-5` run failed with HTTP 400.
- **`models validate --live` failure reasons (`agent_forge/llm/qualification.py`):** the reason now includes the provider's explanation, with the API key and key-shaped strings redacted. Log redaction also covers Gemini's newer `AQ.` key format.

- **First-run polish (#310):**
  - CLI commands send runtime logs to stderr and show only warnings by default. `-v` and `-vv` show INFO and DEBUG logs. `run` prints one result panel that now includes model, estimated cost and tool calls.
  - `agent-forge models list` shows each profile and whether its API key is set.
  - A missing sandbox image fails fast with build and `--sandbox-backend bwrap` hints. A missing `bwrap` names the package to install.
  - Super-Agent integration ignores untracked files such as `__pycache__/`. `super run` exits non-zero when a ticket failed or needs a decision.
  - `agent-forge session list` hides sessions with no turns unless you pass `--all`.
  - ACP iteration updates show the real iteration cap instead of `?`.

- **Hosted service runs (#309):**
  - Hosted runs keep the provider's `base_url` and record the resolved provider. Before, an OpenAI-compatible run went to the public OpenAI endpoint.
  - A failed agent run reports its own error, such as a model error. Before, the error said only that the report was missing.
  - `GET /healthz` reports the default provider when no persona is bound.
  - The hosted-service guide has a copy-paste `clients.toml` and `request.json`.

## [0.8.0] - 2026-11-25

### Added
- **Bounded Hierarchical Subagents (`agent_forge/agent/subagent.py`, `agent_forge/tools/subagent.py`):**
  - Read-only `research` fan-out sharing the parent sandbox plus isolated Git worktree `worker` subagents (`spawn_subagent`) with recursion depth/token/count guards, `--subagents` / `--no-subagents` CLI flags, and orphan worktree cleanup (`#32`).
- **Opt-In Code Mode & Host RPC Bridge (`agent_forge/agent/code_mode.py`, `agent_forge/tools/code_mode.py`):**
  - Progressive tool discovery (`search_tools`) and sandboxed Python orchestration (`execute_code`) over a host RPC bridge preserving `ApprovalGate` checks, secret stripping, idempotency keys, and `RunJournal` replay (`--code-mode`, `#193`).
- **Real Docker Verification & ADE Subagent/Code Mode UX (`agent_forge/agent/chat.py`, `agent_forge/acp/`):**
  - Interactive `/subagents` and `/apply <subagent_id>` chat commands, `[code-mode]` / bridged child progress events in Chat & ACP `session/update`, and real `--network none` Docker integration tests (`#223`).
- **Polyglot Code Intelligence & Post-Edit Diagnostics (`agent_forge/agent/treesitter.py`, `agent_forge/agent/diagnostics.py`, `agent_forge/agent/repo_map.py`):**
  - Optional AST-backed tree-sitter symbol extraction (`pip install 'agent-forge[code-intel]'`), hardened comment/string-stripped polyglot repo maps with enclosing-parent attribution, and opt-in `post_edit_diagnostics` / `--diagnostics` sandbox checks wired into both `react_loop` and `HostToolBridge` (`#224`, ADR-028).
- **Paired Benchmark Profiles (`agent_forge/eval/deterministic.py`):**
  - Added `--include-paired` to `python -m agent_forge.eval` to score `deterministic-oracle-code-mode` and `deterministic-oracle-subagents` alongside baseline profiles (`#225`).

### Changed
- Package version bumped from `0.7.0` to `0.8.0` in `pyproject.toml` and `agent_forge/__init__.py`.
- Checked in refreshed full 12-task paired deterministic baseline at `docs/eval/baseline-v0.8.0.{json,md}` (`#225`).

## [0.7.0] - 2026-11-24

### Added
- **Provider API v2, OpenAI-Compatible & OpenRouter Adapters (`agent_forge/llm/`):**
  - Provider capability negotiation (`capabilities.py`), OpenAI Responses API migration, and policy-driven per-turn model routing (`router.py`).
  - Config-only `openai-compatible` support for local Ollama, vLLM, and `llama.cpp` endpoints (`#46`).
  - First-class `openrouter` gateway provider with fallback `models`, routing/privacy controls (`allow_fallbacks`, `require_parameters`, `data_collection`, `zdr`), `reasoning_details` multi-turn preservation, and gateway-reported cost tracking (`#145`).
  - Refreshed frontier model metadata, per-profile USD/1M pricing overrides, and reasoning/thinking knobs (`#198`).
- **Harness Core, Verification & Recovery (`agent_forge/agent/`, `agent_forge/orchestration/`):**
  - Context Engine (`context.py`, `instructions.py`, `repo_map.py`) with hierarchical instruction discovery, repository maps, working-set pinning, and two-stage compaction (`#24`).
  - Verification-aware `CompletionContract` enforcement (`#139`), fsynced `RunJournal` with idempotency keys & `replay` (`#138`), and worktree-isolated parallel agent execution (`#33`).
  - Resumable PTY terminal sessions with bounded pagination and PGID orphan cleanup (`#137`).
- **IDE Interop, External Tools & Universal Polyglot Sandbox (`agent_forge/acp/`, `agent_forge/tools/`, `agent_forge/sandbox/`):**
  - External MCP stdio/HTTP client with circuit breaker & `ApprovalGate` enforcement (`#40`), plus ACP JSON-RPC 2.0 server (`agent-forge acp`, `#47`).
  - Host-brokered service auth (`agent-forge auth`) and `git_push` (`#196`).
  - Polyglot toolchain auto-detection & greenfield verification (`#197`), zero-wrapper stock Docker images & Bubblewrap host-toolchain passthrough (`#202`), `.devcontainer.json` + `Dockerfile.universal` (`mise`) + two-phase `setup_command` (`#203`), and declarative `Tool` approval hooks & host egress proxy (`#204`).
- **Agentic Development Environment (ADE) Sessions (`agent_forge/agent/session.py`, `chat.py`, `workspace_undo.py`):**
  - Durable `DevSession` & `SessionStore` with `ContextEngine` snapshot serialization (`#205`) and stateful ACP `session/load` replay (`#206`).
  - Interactive `agent-forge chat` REPL & `agent-forge session list|show|compact|delete` with warm session-scoped Docker sandboxes (`#207`), live token streaming (`EventType.ASSISTANT_DELTA`), tool progress & persistent prompt history (`#214`), and workspace controls (`/diff`, `/undo`, `/sessions`, `/resume`, `#215`).

### Changed
- Package version bumped from `0.6.0` to `0.7.0` in `pyproject.toml` and `agent_forge/__init__.py`; `acp/protocol.py` and `tools/mcp.py` now read `__version__` directly instead of duplicating literal version strings.
- Checked in refreshed full deterministic eval baseline at `docs/eval/baseline-v0.7.0.{json,md}` (`#216`).
