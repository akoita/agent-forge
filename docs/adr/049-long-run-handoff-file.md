# ADR-049: Long-Run Handoff File, Done Condition and Judge

- **Status:** Accepted
- **Date:** 2026-12-10
- **Issues:** [#300](https://github.com/akoita/agent-forge/issues/300) · Epic [#277](https://github.com/akoita/agent-forge/issues/277)
- **Deciders:** `@akoita`
- **Implements:** the long-running runs item of [ADR-032](032-evidence-gated-orchestration-and-core-package-boundary.md)

## Context

Compaction summarizes old tool output, but a run that keeps going compacts again and again, and each pass loses detail. A run also decides for itself when it is done, and the completion contract only checks what the run's own configuration declares. Long runs need a clean restart point, a fixed finish line set before work starts, and a second opinion that cannot change the work.

## Decision

1. **Reset from a handoff file.** When `agent.context_reset_tokens` is above 0 and the estimated conversation size passes it between turns, the run writes `handoff-<N>.md` beside its journal, keeps only the system prompt, and adds the handoff as a user message. The reset happens between turns, so no tool call loses its result. Off (0) by default.
2. **The handoff format is `handoff-v1`.** The first line is a marker comment; the sections follow in this order:

   ```markdown
   <!-- handoff-v1 run=<run id> reset=<N> iteration=<step> -->
   # Handoff
   (one paragraph telling the model to continue, not restart)
   ## Goal            the task text
   ## Done condition  the done-condition file, or "(none declared)"
   ## Progress        steps taken, files changed, last check and its exit code
   ## Recent actions  the last 8 tool calls with their main argument
   ## Open failures   failing checks the working set still tracks, or "none"
   ## Next step       the model's last note
   ```

   A change that removes or reorders a section, or changes the marker, gets a new schema version.
3. **Resets are journaled.** A `context_reset` entry records the reset number, handoff path, estimated tokens before, messages dropped and threshold. Journal replay keeps the system prompt and only the messages after the last reset, so a resumed run starts from the same context.
4. **Done condition fixed before work starts.** `agent.done_condition_file` names a file in the repository. The run shows it to the model once and records its SHA-256. A `check: <command>` line gives the command. The completion contract gains a `done_condition` clause: the file is unchanged and the check passes in the sandbox.
5. **Independent judge.** `agent.judge_enabled` adds an `independent_judge` clause, evaluated before the done-condition clause. The judge is a separate run with its own context and journal (`<run>-judge-<N>.jsonl`), read-only tools, approvals denied and `agent.judge_max_iterations` steps. It answers with `{"verdict": "pass" | "fail", "reasons": [...]}`; anything else fails. Its tokens count toward the run. `agent.judge_model` picks a different model. A failed clause sends its reasons back to the agent while the contract's remediation attempts last.

```mermaid
flowchart TD
    Turn["Next turn"] --> Size{"Context over<br/>context_reset_tokens?"}
    Size -- no --> Model["Call the model"]
    Size -- yes --> Write["Write handoff-N.md<br/>journal context_reset"]
    Write --> Fresh["Keep system prompt<br/>+ handoff message"]
    Fresh --> Model
    Model --> Done{"Model says done?"}
    Done -- no --> Turn
    Done -- yes --> Judge["independent_judge<br/>(read-only, own context)"]
    Judge --> Check["done_condition<br/>(file unchanged, check passes)"]
    Check -- pass --> Complete["Completed"]
    Judge -- fail --> Fix{"Remediation<br/>attempts left?"}
    Check -- fail --> Fix
    Fix -- yes --> Turn
    Fix -- no --> Failed["verification_failed"]
```

## Consequences

- A run can outlast one context window without stacking summaries of summaries. Each reset costs re-reading files; the [live report](../eval/long-runs-2026-12.md) measured 40% more tokens for 9 resets on a short task, so the default stays off.
- The finish line is set by whoever starts the run, not by the agent, and the agent cannot edit it without failing the contract.
- The judge cannot edit tests or the done condition, because its tools are read-only. It also cannot run commands, so the done-condition check stays the executable proof.
- The handoff is plain Markdown in the run folder, so a person can read or edit it before resuming.
