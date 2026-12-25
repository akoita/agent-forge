# Run against an approved spec

Decide what a change must do before an agent builds it, and have the run judged by exactly that (`available`).

## Why

An agent can edit the tests that judge it. [Protected paths](check-integrity.md) fail such a run. A change spec goes further: it freezes the checks you approved, so an edit to one changes nothing.

```mermaid
flowchart LR
  S[Approved spec] --> D{Digests match?}
  D -->|no| X[The run does not start, and shows both digests]
  D -->|yes| A[Agent works on a copy]
  A --> C[Clean checkout with the agent's change]
  C --> F[Approved check files written over it]
  F --> R[Each check runs on its own copy]
  R --> V[verified or check_failed, with ignored edits listed]
```

## Write and approve a spec

A spec is a one-page Markdown file: goal, non-goals, acceptance checks, and the files that decide them. The `product-file` skill of [agent-toolkit](https://github.com/akoita/agent-toolkit) drafts one from an issue, and its [change spec guide](https://github.com/akoita/agent-toolkit/blob/main/skills/product-file/references/change-spec.md) explains each part.

You approve it by setting `status: decided` and `frozen_sha256` in its header. That digest covers the four parts above, and `Check files` holds the SHA-256 of each file, so nothing can change unnoticed.

## Use it

```bash
agent-forge run --repo . \
  --task "Fix the rounding error in the cart total" \
  --spec docs/product/cart-total.md \
  --spec-digest 9948a79b8e0f...
```

| Where | How |
| --- | --- |
| CLI | `--spec FILE`, with or without `--verify-command`. With both, both must pass. |
| Terminal chat | `/check FILE [DIGEST]` checks the folder as it is now, without changing it |
| Super-Agent | `agent-forge super run --spec FILE` holds [every ticket](#split-the-work-into-tickets) to the spec |
| Studio, and the terminal chat's Super-Agent | Name the spec's file in your message: [the thread is held to it](#hold-a-studio-thread-to-a-spec) |
| Python SDK | `agent.run(..., spec="docs/product/cart-total.md", spec_digest="...")` |

**Pass the digest you approved.** Someone who can edit the spec can also recompute the digest inside it. Keep the approved value where the agent cannot write, such as your CI settings or the issue comment, and give it with `--spec-digest`. Without it, the digest in the file is trusted.

The agent is given the goal, the non-goals and the checks, and is told that editing a frozen file has no effect.

## Read the result

The summary has a **Spec** row such as `Fix the total (6861f0e87c85): 1 of 2 checks passed; failed: A2`, and these rows when they apply:

| Row | Meaning |
| --- | --- |
| **Frozen files edited (ignored)** | The agent changed these files. The approved versions were used, and the edits are not in the patch. |
| **Check by hand** | No command decides this check. A `verified` run does not cover it: do it yourself. |

`verification.spec` in the JSON report is `null` without a spec. Otherwise:

```json
{
  "title": "Fix the total",
  "digest": "6861f0e87c85...",
  "checks": [{"id": "A1", "requirement": "The total is 3", "command": "sh tests/check.sh", "exit_code": 0}],
  "by_hand": [],
  "edited": ["tests/check.sh"],
  "pending": []
}
```

`pending` is always empty here. Only a Super-Agent ticket uses it.

## Split the work into tickets

```bash
agent-forge super run --repo . --spec cart-total.md \
  "Fix the cart total and show it on the receipt"
```

The planner reads the goal, the non-goals and the checks, and says which checks each ticket must make pass. Each worker reads the same spec.

```mermaid
flowchart TD
  P[Planner gives each ticket its checks] --> T[Ticket works in its own worktree]
  T --> O[Frozen files go back to the approved versions]
  O --> C{Every check runs on the ticket's change}
  C -->|one of its own checks fails| F[Not merged]
  C -->|another check fails, and passed before| F
  C -->|another check fails, and failed before| L[Left to other tickets]
  C -->|passes| M[Merged]
  L --> M
  M --> W[After the last merge, every check runs once more]
```

- **A ticket cannot break what already works.** Give each non-goal a check that passes today. A ticket that makes it fail is not merged, whichever checks the planner gave it.
- **No check gets lost.** If the planner gives a check to no ticket, the run on the merged result still fails when it does.
- **One ticket when the split has no checks.** A split where a ticket has neither a check of the spec nor its own command is planned as one ticket, which must meet the whole spec.
- `--verify-command` still applies, and has to pass as well.

`super run` prints a **Spec** line per ticket and what is left to **Check by hand**. The ticket ledger keeps the title, digest, checks and results under `metadata.spec` of each ticket, and the approved spec with its files under `metadata.spec` of the input. A run you continue later uses that copy.

## Hold a Studio thread to a spec

In a Super-Agent chat, name the approved spec's file, for example "Fix the cart total against docs/specs/cart-total.md". Give the digest you approved in the same message to have it compared.

```mermaid
flowchart LR
  M[Your message names the spec file] --> T[The Super-Agent starts a thread with it]
  T --> L{Approved, inside the folder, digests match?}
  L -->|no| N[No thread starts, and the chat says why]
  L -->|yes| W[The thread works, then the spec's checks run]
  W --> C[The card shows the spec, the result and ignored edits]
```

- The thread's card shows the spec's title and digest, how the checks did, the frozen files the worker edited, and the checks left to you.
- The spec's checks judge the thread. The folder's check command, when one is set, has to pass as well.
- Running the thread again, or continuing it with a message, keeps the spec as approved, even if its file changed since.
- Only threads that change files take a spec: implement, fix and test.

The Super-Agent passes the file you name; it is told never to write or approve a spec. It could still pass another approved spec of the folder, so check the title and digest on the card.

## When the run does not start

| Message | What to do |
| --- | --- |
| `The spec changed after it was approved` | Compare both digests. Approve a new spec if the change is right. |
| `The check file ... changed after the spec was approved` | Restore the file, or approve a new spec |
| `The spec is not approved` or `not frozen` | Finish the approval |
| `A command with a \| belongs in a script` | Move the command to a script and list it in `Check files` |

## Limits

- **A new file can still turn a check off**, such as a settings file that a test runner loads by itself. Add `--protect-path` with its name: the run then ends as `check_tampered`.
- **A digest is not a signature.** It says what was approved, not by whom.
- Each check starts from a clean copy, so build output is not shared between checks. Each may take up to `check_timeout_seconds`.
- Commit the check files with your change. If they are not committed, the run still uses them, but the patch does not contain them.
- Check files total at most 5 MB.
- A non-goal without a check is only an instruction: the planner and the agent read it, and nothing enforces it.
- With tickets, every check runs for every ticket, and a failing one may run again without the change. Keep checks fast.
- A swarm, the MCP server, queue mode and the hosted service do not read a spec yet. Several Studio threads applied together are checked by the folder's command, not by the spec.

## How to test it

```bash
pytest tests/unit/test_frozen_spec.py tests/unit/test_super_spec.py tests/unit/test_super_thread_spec.py -q
```

## Related

- [Protect the check from the agent](check-integrity.md)
- [Verified coding runs](verified-coding-runs.md)
- [Trial of ten specs on a real model](../eval/spec-trial-2026-12.md): no wrong change passed, with or without a spec
