# Super-Agent orchestration and declarative systems

Project-level Router–Worker ticket orchestration (`agent-forge super`) and declarative multi-agent topologies (`agent-forge system`) (`partial`).

## What it does

- **Super-Agent (`agent-forge super`):** Routes user requests via `IntakeRouter` and an admission matrix (`guarded`, `strict`, `auto`) into a persistent `TicketLedger`, dispatches parallel worktree workers, verifies candidates, and integrates passing branches (`--auto-integrate`).
- **Ticket planning:** A model splits each request into tickets with scopes, dependencies, kind and risk (`super_agent.planner = "auto"`, the default, whenever the planner's provider has a key). The request carries the plan's JSON schema as a structured-output format, so Claude, OpenAI and Gemini models answer in that shape, and the plan is still checked against the ticket schema. When the call fails or the answer is invalid, or no key is set, the heuristic split answers instead. That split reads list markers and file names. The request, raw answer, drafts, tokens and cost are journaled on the input under `metadata.planner`, and `replay_planner(ledger, input_id)` routes the same tickets again without a model. The planning call's tokens count against the run budget. A ticket whose text names a destructive action is flagged for approval whatever the model says. Results: [planner eval](../eval/super-planner-2026-12.md).
- **Checks per part, then the whole input:** When the planner splits work that changes files, it gives each ticket a `check_command` that runs only that part's tests, such as `pytest tests/test_a.py`. A ticket is checked with its own command, not the folder's verify command, because the other parts' tests still fail until they merge. Once every ticket of an input has merged, the verify command runs once on the merged result and is stored under `metadata.input_check` on the input. A failure goes to the inbox as an `input_check` item with the end of the output; it stays open until you answer it, and Studio offers **Fix in a thread**. `agent-forge super run` prints the result and exits 1 on a failure.
- **One ticket when no part can pass alone:** With a verify command set, a split where some ticket has no `check_command` and does not depend on every other changing ticket is planned as one ticket. The planner record says so under `split_merged`.
- **Held to an approved spec:** `super run --spec FILE` gives the planner and every worker a [change spec you approved](change-specs.md#split-the-work-into-tickets). Each ticket must pass its part of the spec's checks and may not break the others. In a Super-Agent chat, in Studio or the terminal, name the spec's file: the [thread is held to it](change-specs.md#hold-a-studio-thread-to-a-spec) and its card shows the result.
- **No-change tickets:** When a worker returns an empty patch, the Super-Agent runs the verify command on the unchanged base revision. If it passes, the ticket is marked `integrated` with `verification_reason: already_satisfied`, because earlier work already did the job. Otherwise the ticket retries, then goes to the inbox. With no verify command, nothing can check the base, so the ticket ends at once as `integrated` with `verification_reason: no_change`; Studio shows it as **Nothing to change**.
- **No verify command:** When neither a verify command nor a verifier is set, a changed ticket goes straight to `ready_for_review` with `verification_reason: unverified`. It does not retry or wait in the inbox. Automatic and bulk integration skip it; you integrate it by name after you review the diff.
- **Issue intake (`agent-forge super intake`):** Reads the GitHub issues that carry `super_agent.intake_label` (default `agent-forge`) and routes each open one once, keyed `issue:<owner/name>#<number>`. The input and its tickets carry `metadata.issue` with repo, number and URL. Only a model planner may split an issue; any other split becomes one ticket (`kept_whole` in the planner record), so headings and acceptance criteria never become tickets. Closing an issue cancels its tickets that no worker has started and resolves inbox items left with no open ticket. The label is the trust gate: only people with triage access can add one, so never let an issue template add it. Polling only for now; run it from cron or a scheduled workflow. Code: [`issue_intake.py`](../../agent_forge/orchestration/issue_intake.py). An issue that also has `super_agent.incident_label` (default `incident`) becomes one ticket whose new test must fail first: see [incident to verified fix](incident-to-fix.md).
- **Report back on the issue (`agent-forge super report`, or Needs you in Studio):** one comment per intake issue, posted only after a person read it. It has the overall status, a row per ticket (state, check, pull request from `metadata.pr_url`), what each change did to [its own check](check-integrity.md#read-what-a-ticket-did-to-its-check), its risk with reasons, and its risk lane. A hidden marker `<!-- agent-forge:issue-report <input id> -->` and `metadata.issue_report` (comment id, digest, skipped digest) make later runs edit the same comment. Studio posts only the digest the person read; a result that changed meanwhile is shown again. Without a terminal, `super report` posts nothing unless `--yes` is given. Code: [`issue_report.py`](../../agent_forge/super_agent/issue_report.py), [`result_facts.py`](../../agent_forge/super_agent/result_facts.py).
- **Pull requests that are quick to review:** a thread's pull request starts with the same facts, plus what was not checked and up to five files to read first: files of the check, then files a risk rule names, then those with the most changed lines. They come from the ticket's record. The agent's report follows, so it cannot pass for them. Code: [`thread_pr_text.py`](../../agent_forge/super_agent/thread_pr_text.py).
- **Studio Super-Agent chat:** A conversational supervisor that starts worker threads, follows them, steers or stops them. A finished thread merges into your branch on its own; its diff and conversation stay in the thread. See [Use it in Studio](#use-it-in-studio).
- **Declarative `system.yaml` (`agent_forge_cloud.systems`):** Validates `agent-forge.io/v1alpha1` multi-agent graphs (cycles, reachability, secrets, egress rules, budgets), computes topological execution stages, and runs local dry-run simulations.

## Risk lanes

Each ticket goes to a lane by the paths and labels it touches (#841). A lane sets the admission mode and whether the change may land alone. Code: [`lanes.py`](../../agent_forge/orchestration/lanes.py).

```mermaid
flowchart LR
  T[Ticket: scope and labels] --> A{Lane rules}
  A --> AD[Admission with the lane's mode]
  AD --> W[Worker and check]
  W --> L{Lane rules on the real diff}
  L -->|lands alone| M[Integrated]
  L -->|needs a person| R[Review item in the inbox]
  R -->|person approves| M
```

| Lane | Admission | Lands | Budget |
| --- | --- | --- | --- |
| `unattended` | `auto` | alone once checked | default |
| `fast` (default lane) | `guarded` | alone once checked | default |
| `long` | `guarded` | when a person lands it | 40 steps, 1.6M tokens at least |
| `always-human` | `strict` | when a person lands it | default |

- **Turn it on:** `super_agent.risk_lanes = true`, a `.agent-forge/lanes.toml` in the folder, or `[lanes]` in its [change policy](change-policy.md#lane-rules). Setting lanes in both files is an error.
- **Rules:** path globs (`**` spans folders, `*` does not) and labels, case-insensitive. The strictest matching lane wins; no match means the default lane. Labels come from the input's `metadata.labels`, which the issue intake fills.
- **Built-in rules** send to `always-human`: migrations (`**/migrations/**`, `**/*.sql`), sign-in and secrets (`**/auth/**`, `**/*secret*`, `**/.env*`), billing, dependency manifests and lock files, and CI workflows.
- **Admission** routes on the planned `scope_globs`. A scope of `**` says nothing, so it does not match.
- **Landing** routes again on `git diff --name-only` of the ticket's branch. The stricter lane is recorded under `metadata.lane`. An automatic integration pass skips a ticket whose lane needs a person and opens one `review_bundle` item. Approving it in Studio, or `agent-forge super integrate --ticket <id>`, lands it.
- A `strict` lane ignores `strict_mutation` in auto-approved categories.

Studio threads are not gated by lanes yet.

```toml
# .agent-forge/lanes.toml
default_lane = "fast"
default_rules = true            # keep the built-in always-human rules

[lanes.long]
max_iterations = 60             # override a built-in lane

[[rules]]
lane = "unattended"
paths = ["docs/**"]
reason = "documentation"

[[rules]]
lane = "always-human"
labels = ["security"]
owners = ["security-team"]      # their queue shows these tickets
```

## One queue per person

Every open inbox item is an approval, a review or a question, with owners (#842). Code: [`person_queue.py`](../../agent_forge/orchestration/person_queue.py).

- **Owners** come from `metadata.owners` on the input (the issue intake writes the issue's assignees) and on tickets (a lane rule's `owners`, added at admission and again at landing).
- **Who you are:** `super_agent.person`. Matching ignores case and a leading `@`. An item with no owner is for anyone.
- **Terminal:** `agent-forge super inbox` lists your queue, `--person NAME` someone else's, `--everyone` all; JSON adds `group` and `owners`. Answer with `agent-forge super approve`.
- **Studio:** the threads response's `inbox` entries carry `group`, `owners` and `mine` (`null` when no person is set). **Needs you** shows **Yours** and **Team**.
- Both read `person_queue()`, a view of unresolved items, so an item appears once and leaves when answered.

### The team's queue

With [invited people](../guide/projects-and-chats.md#invite-someone-to-a-chat), the same queue serves a team (#876). Code: [`team_queue.py`](../../agent_forge/orchestration/team_queue.py).

- **Who asks** is the signed-in person; `super_agent.person` stays for one user and the terminal.
- **Assignment:** `assign()` writes `owners` and `owners_assigned: {by, role, at}` on the item's tickets, a ledger record. Assigned owners replace those from the issue and the lane. `POST /workspace/super/threads/inbox/{item_id}/assign` with `{owners}`; `agent-forge super assign ITEM_ID [NAME...]`.
- **Answering:** `may_answer(person, kind)`. The owner answers everything. A collaborator answers questions, and approvals and reviews when their ceiling is above `review`, because both can land work. A viewer answers nothing. The resolve routes return 403 otherwise.
- **Studio:** `inbox` entries also carry `can_answer`, `can_assign` and `assigned_by`. **Needs you** shows **Yours** and **Team**. `agent-forge super inbox --team` lists every open item with its owners.
- Not yet: approvals waiting in a shared chat do not appear in the queue.

## Where it runs

- **Available locally:** `agent-forge super`, `agent-forge system`, Studio Super-Agent chat (`/workspace/super/*`), Python `SystemBuilder` (`agent_forge_cloud.systems`; `agent-forge system` and the Python SDK need `pip install -e packages/agent-forge-cloud`), and TypeScript `SystemBuilder` (`apps/studio/src/sdk/systemSdk.ts`).
- **Delivered:** the multi-tenant reference [control plane](../control-plane.md) (`#253`), with `deploy run --live` for real execution (`#299`).
- **Paused:** the observability and kill-switch Admin Console (`#254`), until Milestone 19 closes.

## How to use it

```bash
# Super-Agent ticket intake and status
agent-forge super run --repo . --verify-command "python -m pytest -q" "Add input validation and tests"
agent-forge super run --repo . --sandbox-backend bwrap --max-cost 0.25 "1. Fix add. 2. Fix mul."
agent-forge super run --repo . --spec cart-total.md "Fix the cart total and show it on the receipt"
agent-forge super status --repo .
agent-forge super intake --repo . --label agent-forge   # labelled GitHub issues become tickets
agent-forge super report --repo .                       # shows each issue's comment, asks, then posts it
agent-forge super integrate --repo .
agent-forge super integrate --repo . --ticket tkt-1234abcd   # also merges an unchecked ticket

# Grade the ticket planner against the heuristic split (routing only; about $0.01 on Haiku)
python -m agent_forge.eval.planner_eval --max-usd 0.2 --output-dir /tmp/planner-eval

# Declarative system.yaml validation, planning, and dry-run
agent-forge system validate examples/systems/multi-agent-coding.yaml
agent-forge system plan examples/systems/multi-agent-coding.yaml --output-format mermaid
agent-forge system run examples/systems/single-agent.yaml --goal "Fix health endpoint" --repo . --dry-run
```

## Use it in Studio

Open the Super-Agent from the activity bar. Threads, landing their work, models, failures and swarms are covered in [Super-Agent in Studio](studio-super-agent.md).

## How to test it

```bash
pytest tests/unit/test_super_agent.py tests/unit/test_issue_intake.py tests/unit/test_incident_intake.py tests/unit/test_lanes.py tests/unit/test_person_queue.py tests/unit/test_issue_report.py tests/unit/test_super_planner.py tests/unit/test_super_agent_dispatcher.py tests/unit/test_super_input_check.py tests/unit/test_super_agent_surfaces.py tests/unit/test_studio_super_dispatch.py tests/unit/test_super_threads.py tests/unit/test_system_spec.py tests/eval/test_super_agent_eval.py -v
(cd apps/studio && npx vitest run src/__tests__/SuperAgentPanel.test.tsx)
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| Super-Agent CLI | `agent-forge super run \| intake \| report \| status \| inbox \| approve \| integrate` | Ticket ledger and worktree worker dispatch |
| Systems CLI | `agent-forge system validate \| plan \| run` | Validate, plan, and dry-run `system.yaml` |
| Studio supervisor session | ACP `session/new` with `_meta.agentForge.role: "supervisor"` | Super-Agent chat with thread tools, plus swarm tools when `super_agent.swarms_enabled` is on |
| Threads HTTP API | `GET /workspace/super/threads` (with the `inbox` Studio shows as **Needs you**), `GET /workspace/super/threads/{id}`, `POST /workspace/super/threads/{id}/message \| message/withdraw \| approve \| cancel \| retry \| integrate \| pull-request`, `POST /workspace/super/threads/inbox/{item_id}/resolve \| fix`, `POST /workspace/super/threads/settings` | Studio thread list and thread view |
| Ticket HTTP API | `GET /workspace/super/state`, `GET /workspace/super/ticket/{id}/diff`, `POST /workspace/super/route \| dispatch \| inbox/resolve \| integrate`, `POST /workspace/super/ticket/{id}/cancel` | Ticket ledger access and diff review |

## Limits

- Status is `partial`, and the Super-Agent is **experimental**: use a single session (`agent-forge run`) by default. On the [orchestration comparison](../eval/orchestration-2026-12.md) (Haiku 5.5, 2026-12-11) it verified 21 of 21 runs, like a single session, at 1.4 times the cost and with no gain on these small tasks. See [status](../status.md).
- `agent-forge super run` prints only the tickets of the input it just routed; `super status` lists the whole ledger. Its `--max-cost` caps each ticket attempt, not the whole input.
- `agent-forge system run` and a control-plane dispatch run the stub simulator by default (`--dry-run`). Reports then say `outcome: simulated` and never claim verification. `agent-forge system run --live` runs real agents and independent checks on this machine ([guide](../system-spec.md#live-runs-on-your-machine)), and `agent-forge deploy run --live` does so in the control plane ([live runs](../control-plane.md#live-runs)). The Admin Console (`#254`) is paused.

## Related

- [System spec (`system.yaml`)](../system-spec.md)
- [ADR-031: Multi-Agent Cloud Platform & Super-Agent](../adr/031-multi-agent-cloud-platform-and-super-agent.md)
- [RFC-005: Super-Agent Project Orchestration](../rfcs/005-super-agent-project-orchestration.md)
- [RFC-006: Super-Agent as a Session Supervisor](../rfcs/006-super-agent-session-supervisor.md) (accepted, first slice implemented)
- [RFC-007: Agent Swarms in the Super-Agent](../rfcs/007-agent-swarms.md) (accepted, [ADR-035](../adr/035-agent-swarms-pattern-runtime.md); runtime, best-of-N, the judge, split, supervisor tools and the Studio swarm card, behind `super_agent.swarms_enabled`)
- [Roadmap](../roadmap.md)
