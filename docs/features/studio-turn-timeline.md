# Following the agent's turn

How the Studio agent panel shows each step of a turn, streams a command's output while it runs, asks for approvals inline, meters the turn against its limits, ends it with a receipt, explains a failed turn with recovery actions, and opens a failed check's log to rerun or fix (`available`).

## What it does

- Folds the tool steps between two agent messages into one line, such as **Read 4 files, ran 2 commands, edited app.py +12 −3**.
- Shows each step by what it did: the command it ran, the file it read or edited, the pattern it searched.
- Streams a running command's output into its card, then shows its exit code and run time.
- Asks for approval inline, says which policy rule asked, and answers by keyboard.
- Keeps long turns cheap to scroll: off-screen rows skip layout and paint.

## Where it runs

Agent Forge Studio (`agent-forge studio`) with the Docker or bwrap sandbox backend. Any ACP client receives the live output; see [ACP IDE interop and Studio](acp-and-studio.md).

## How to use it

Click a folded line to see its steps.

| Step | Card heading | Opened card shows |
| --- | --- | --- |
| Command (`run_shell`) | **Ran** `command`, with run time and a non-zero exit code | The terminal output. It streams in while the command runs. |
| Edit | **Edited** path **+added −removed** | A diff with two lines of context and its hunk count; **Review Diff** opens the diff editor |
| Read, search, list, fetch | **Read** path, **Searched** `pattern`, **Listed** folder, **Fetched** URL | The tool's output |
| Any other tool | The tool name | Its raw JSON input and output |

- The run the agent is working on stays open. It folds when the agent writes its next message.
- A command card opens by itself while it runs and shows the elapsed time. A failed step stays open, and the folded line counts failures.
- A reasoning note is one dim line. Click it for the full text.
- A single step between messages shows as a plain card.
- A command that prints its own status, such as `pytest | tail; echo "EXIT: $?"`, exits 0 whatever happened. When the command echoes `$?` or `PIPESTATUS` and its last output line is `EXIT: N` (or `exit code: N`), that N is its exit code, so a failed check shows as failed.

```mermaid
sequenceDiagram
    participant Sandbox
    participant Loop as Agent loop
    participant Bridge as ACP bridge
    participant Studio
    Loop->>Bridge: tool.called
    Bridge->>Studio: tool_call (in_progress)
    Sandbox-->>Loop: output chunk (every 100 ms)
    Loop->>Bridge: tool.output
    Bridge->>Studio: tool_call_update, _meta.agentForge.outputDelta
    Loop->>Bridge: tool.completed
    Bridge->>Studio: tool_call_update (completed, full output, exit code, duration)
```

Live output stops after 64,000 characters per command. The finished card shows the result the model read, which `run_shell` caps at 50 KB.

### Answering an approval

With `--approval-mode prompt`, a gated step (for example `rm`, `git reset --hard`, a patch that deletes files, or `git push`) stops the turn. The request appears at the end of the timeline and takes focus. It shows the command or file operations, the reason, and the rule the approval gate matched, such as `run_shell command matches /\brm\s+/`. A counter shows how many requests wait.

| Key | Answer |
| --- | --- |
| `Y` or `Enter` | Allow once |
| `A` | Always allow this category for the conversation |
| `P` | Allow commands like this: edit the suggested glob (`rm -f build/a.o` suggests `rm -f *`), then `Enter` |
| `N` or `Esc` | Reject |

- A command pattern approves later commands of this conversation that match it, and is kept when you reopen the conversation.
- A pattern never approves a command with `;`, `&`, `|`, a backtick, `$(`, a redirect or a newline. Those always ask.
- Other ACP clients get the same rule in `_meta.agentForge.policy` of `session/request_permission`, and answer a pattern with `optionId: "allow_pattern"` plus `_meta.agentForge.pattern`.

## Watching the turn's budget

While a turn runs, a meter under the prompt box shows it against its limits. It takes the place of the key hints, and stays after the turn when a limit or the context is at 80 percent or more:

| Gauge | What it counts | Limit |
| --- | --- | --- |
| context | Prompt tokens of the latest model call | Context engine budget, else the model's input limit |
| tokens | Tokens of the turn, with cached input at a tenth. Without a limit, all tokens | `max_tokens_per_run` |
| cost | Estimated USD of the turn | `max_cost_usd` |
| time | Seconds since the turn started | `max_duration_seconds` |

- Past 80 percent of any limit, the meter says so. If a cheaper priced model is configured for the same provider, it offers **Use <model> next**, which switches the model for later turns.
- Totals match the `llm_response` usage in the run journal. `budget_tokens` is the weighted count that the token limit uses.
- Other ACP clients get the same values in the `_agentforge/usage` extension notification, which clients that do not know it ignore.

## Reading the turn receipt

Every turn that called a tool ends with a receipt. It is one line: a check or a cross for the verify result, then a summary. Click it for the details, or let it open by itself when files changed, a check failed or a problem was reported:

- Files the agent edited with its file tools, with added and removed lines. Click a file to open it. Files that a command changed are not listed.
- Commands run, with exit code and duration.
- The verify command and its result, when the turn ran one, with the [sandbox that ran it](verified-coding-runs.md#which-sandbox-ran-the-check).
- Cost and duration of the turn.
- Problems the agent reported with `report_problem`, such as a missing dependency or an unclear task, in a box above the files. Fix or answer them before the next turn.

**Copy as Markdown** copies the receipt as a pull request description. The numbers come from the run journal (`~/.agent-forge/runs/<run-id>/journal.jsonl`). Other ACP clients get the receipt in `_meta.agentForge.receipt` of the `session/prompt` response.

## Checking a failed command

The pill beside **Changes** in the top bar shows whether the open chat is working, then how its latest turn was checked:

| Pill | Meaning |
| --- | --- |
| Running | The agent is working on your prompt. The result replaces this when the turn ends. |
| Passed | The turn's verify command passed. |
| Failed | The verify command failed, the run hit an error, or the turn did not end normally. |
| Unchecked | The turn changed files, but no verify command ran. Read the receipt before you trust the change. A turn without file edits, or whose work went to threads, shows no pill. |

A failed command in the middle of a turn does not fail the pill: agents often probe with commands that are expected to fail.

Click the pill to open the verification panel for the latest turn. It shows the turn's last failed command, or its last command when none failed:

- The command, its status and duration, and the full log.
- Failing tests (pytest, Jest, Vitest, Go) and file locations from the log. Click a location to open the file at that line. Paths in installed packages are left out.
- **Rerun** runs the command again in the agent's sandbox. The agent does not see the result. If the sandbox stopped after idling, ask the agent to run it.
- **Ask agent to fix** puts the command and the end of its log in the prompt box, for you to send or edit.

## When a turn fails

A turn that ends in an error shows an error card instead of a raw message:

- What happened and why, in words for Studio rather than for the command line.
- Buttons to recover. **Choose another model** or **Choose another provider** opens a picker in place and applies to the next turn. **Try again** resends the same prompt. **Start a new conversation** opens a fresh session.
- **Details** shows the provider's message, the run id and the journal entry that recorded the failure, with **Copy journal path**.

| Error | Title | Actions |
| --- | --- | --- |
| Quota used up | The model's quota is used up | Choose another model or provider, try again |
| Rate limited | The provider is rate limiting requests | Try again, choose another model |
| Key not set | No API key is set for this provider | Add an API key, choose another provider |
| Key rejected | The provider rejected the API key | Add an API key, choose another provider, try again |
| Context full | The conversation no longer fits the model's context | New conversation, choose another model |
| Sandbox did not start | The agent's sandbox could not start | Try again |
| Network | The provider could not be reached | Try again |

A key error names the variable, such as `ANTHROPIC_API_KEY`. **Add an API key** opens the API keys dialog for the provider. Errors the agent does not describe keep the banner above the prompt box.

## How to test it

```bash
pytest tests/unit/test_live_tool_output.py tests/unit/test_acp_conformance.py tests/unit/test_acp_inline_approvals.py tests/unit/test_run_meter.py tests/unit/test_turn_receipt.py tests/unit/test_verification_rerun.py tests/unit/test_error_catalog.py -v
pytest tests/integration/test_tools_integration.py -k Streaming -v  # needs Docker
(cd apps/studio && npx vitest run src/__tests__/TurnTimeline.test.tsx src/__tests__/ApprovalDialog.test.tsx src/__tests__/RunMeter.test.tsx src/__tests__/TurnReceipt.test.tsx src/__tests__/VerificationPanel.test.tsx src/__tests__/ErrorCard.test.tsx)
```

## Limits

- Only `run_shell` streams its output. Commands started with `shell_start` show theirs in the **Processes** tray; see [Working with the agent in Studio](studio-agent-workflow.md#seeing-and-stopping-what-the-agent-left-running).
- The run journal (`stream.jsonl`) does not store live output. A reloaded conversation shows each command's final output.

## Related

- [The proof trail in Studio](studio-proof-trail.md)
- [Working with the agent in Studio](studio-agent-workflow.md)
- [ACP IDE interop and Studio](acp-and-studio.md)
