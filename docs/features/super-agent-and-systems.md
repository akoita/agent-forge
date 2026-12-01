# Super-Agent orchestration and declarative systems

Project-level Router–Worker ticket orchestration (`agent-forge super`) and declarative multi-agent topologies (`agent-forge system`) (`partial`).

## What it does

- **Super-Agent (`agent-forge super`):** Routes user requests via `IntakeRouter` and an admission matrix (`guarded`, `strict`, `auto`) into a persistent `TicketLedger`, dispatches parallel worktree workers, verifies candidates, and integrates passing branches (`--auto-integrate`).
- **No-change tickets:** When a worker returns an empty patch, the Super-Agent runs the verify command on the unchanged base revision. If it passes, the ticket is marked `integrated` with `verification_reason: already_satisfied`, because earlier work already did the job. Otherwise the ticket retries, then goes to the inbox.
- **No verify command:** When neither a verify command nor a verifier is set, a changed ticket goes straight to `ready_for_review` with `verification_reason: unverified`. It does not retry or wait in the inbox. Automatic and bulk integration skip it; you integrate it by name after you review the diff.
- **Studio Super-Agent chat:** A conversational supervisor that starts worker threads, follows them, steers or stops them, and integrates them after you approve. See [Use it in Studio](#use-it-in-studio).
- **Declarative `system.yaml` (`agent_forge.systems`):** Validates `agent-forge.io/v1alpha1` multi-agent graphs (cycles, reachability, secrets, egress rules, budgets), computes topological execution stages, and runs local dry-run simulations.

## Where it runs

- **Available locally:** `agent-forge super`, `agent-forge system`, Studio Super-Agent chat (`/workspace/super/*`), Python `SystemBuilder` (`agent_forge.systems`), and TypeScript `SystemBuilder` (`apps/studio/src/sdk/systemSdk.ts`).
- **Planned:** Managed multi-tenant cloud control plane and observability/kill-switch Admin Console (Milestone 18 issues `#253`–`#254`).

## How to use it

```bash
# Super-Agent ticket intake and status
agent-forge super run --repo . --verify-command "python -m pytest -q" "Add input validation and tests"
agent-forge super status --repo .
agent-forge super integrate --repo .
agent-forge super integrate --repo . --ticket tkt-1234abcd   # also merges an unchecked ticket

# Declarative system.yaml validation, planning, and dry-run
agent-forge system validate examples/systems/multi-agent-coding.yaml
agent-forge system plan examples/systems/multi-agent-coding.yaml --output-format mermaid
agent-forge system run examples/systems/single-agent.yaml --goal "Fix health endpoint" --repo . --dry-run
```

## Use it in Studio

Open the Super-Agent from the activity bar on the left. It is a chat, like the Agent panel, and takes the Agent's place until you close it. Tell it what you want; it starts worker threads, follows them and reports back.

A **thread** is one ticket that a worker runs in its own git worktree. When the worker finishes, the check command runs. You review the diff and decide whether to integrate it.

```mermaid
flowchart LR
  U[You ask in the chat] --> S[Super-Agent]
  S -->|start_thread| W[Working]
  W --> C[Checking]
  C -->|check passes| R[Ready]
  C -->|no check set| RU[Ready, unchecked]
  C -->|check fails| N[Needs you]
  N -->|Let it run or a message| W
  R -->|Review diff, Integrate after you allow it| M[Merged]
  RU -->|Review diff, Integrate after you allow it| M
```

1. Ask for a change, for example `Add subtract() to calc.py with a test, and a multiply() too`. The Super-Agent starts one thread per independent change.
2. Follow the threads in the list above the chat. Each row shows its status, the step the worker is on, and the elapsed time. The Super-Agent slot on the activity bar pulses while threads work and shows how many need you.
3. Open any thread at any time. You see its live steps, the worker's report, the full conversation and its instructions.
4. In a thread, use **Message this thread** to steer it. A message to a running thread is applied when its current attempt ends; a message to a finished thread runs it again from a fresh copy with your note.
5. Use **Review diff**, then **Integrate**. You can also ask the Super-Agent to integrate; it always asks you first through an approval card.
6. Use **Stop** on a running thread, or **Let it run** on one that waits for your approval.

The gear button holds the settings: the check command and the model workers use. An empty check falls back to `super_agent.verify_command` from `agent-forge.toml`; with neither, changes arrive marked **Ready, unchecked**.

The Super-Agent never approves anything for you. It cannot let a waiting thread run, and integrating needs your approval.

### Swarms (experimental)

A swarm runs several threads on one goal and keeps one result ([RFC-007](../rfcs/007-agent-swarms.md)). Swarms are off by default; turn them on with `super_agent.swarms_enabled = true` in `agent-forge.toml`.

With swarms on, the Super-Agent gets five more tools. Only the `best_of_n` pattern can be started today.

| Tool | What it does | Asks you first |
| --- | --- | --- |
| `start_swarm` | Starts a swarm from a plan: title, goal, pattern, and `count` with shared `instructions` or a `members` list | Yes. The card shows the members, models, estimated cost and the hard caps |
| `wait_for_swarm` | Waits until the members finish or a cap stops the swarm, then returns one digest | No |
| `read_swarm` | Reads one swarm with its candidates, or lists all swarms | No |
| `cancel_swarm` | Stops the members and removes their branches | No |
| `integrate_swarm` | Merges the member you chose and discards the others | Yes, always, even with `approval_mode = "auto"` |

The estimate assumes each member uses up to `super_agent.default_ticket_max_tokens`, with a tenth of them as output, priced at the member's model rate. If a model has no known price, the card says the cost is unknown. The cost cap (`swarm_default_max_cost_usd`, $1 by default) stops the swarm whatever the estimate says.

The Super-Agent recommends a candidate but never picks one on its own. The member that gets merged is the one named on the approval card you accept.

## How to test it

```bash
pytest tests/unit/test_super_agent.py tests/unit/test_super_agent_dispatcher.py tests/unit/test_super_agent_surfaces.py tests/unit/test_studio_super_dispatch.py tests/unit/test_super_threads.py tests/unit/test_super_swarms.py tests/unit/test_system_spec.py tests/eval/test_super_agent_eval.py -v
(cd apps/studio && npx vitest run src/__tests__/SuperAgentPanel.test.tsx)
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| Super-Agent CLI | `agent-forge super route \| status \| inbox \| resolve \| integrate` | Ticket ledger and worktree worker dispatch |
| Systems CLI | `agent-forge system validate \| plan \| run` | Validate, plan, and dry-run `system.yaml` |
| Studio supervisor session | ACP `session/new` with `_meta.agentForge.role: "supervisor"` | Super-Agent chat with thread tools, plus swarm tools when `super_agent.swarms_enabled` is on |
| Threads HTTP API | `GET /workspace/super/threads`, `GET /workspace/super/threads/{id}`, `POST /workspace/super/threads/{id}/message \| approve \| cancel \| integrate`, `POST /workspace/super/threads/settings` | Studio thread list and thread view |
| Ticket HTTP API | `GET /workspace/super/state`, `GET /workspace/super/ticket/{id}/diff`, `POST /workspace/super/route \| dispatch \| inbox/resolve \| integrate`, `POST /workspace/super/ticket/{id}/cancel` | Ticket ledger access and diff review |

## Limits

- Status is `partial`: local Super-Agent orchestration and `system.yaml` validation and planning are shipped and tested deterministically. Live-model evidence is one two-ticket smoke run on Claude Haiku 5.5 and Sonnet 5.5 (2026-11-30); there is no benchmark yet. See [status](../status.md).
- `agent-forge system run` and every control-plane dispatch (`agent-forge deploy run`, `#253`) run the stub simulator unless a real worker and check are supplied. Reports say `outcome: simulated` and never claim verification. Real control-plane execution is planned in Milestone 22; the Admin Console (`#254`) is paused.

## Related

- [System spec (`system.yaml`)](../system-spec.md)
- [ADR-031: Multi-Agent Cloud Platform & Super-Agent](../adr/031-multi-agent-cloud-platform-and-super-agent.md)
- [RFC-005: Super-Agent Project Orchestration](../rfcs/005-super-agent-project-orchestration.md)
- [RFC-006: Super-Agent as a Session Supervisor](../rfcs/006-super-agent-session-supervisor.md) (accepted, first slice implemented)
- [RFC-007: Agent Swarms in the Super-Agent](../rfcs/007-agent-swarms.md) (accepted, [ADR-035](../adr/035-agent-swarms-pattern-runtime.md); runtime, best-of-N and supervisor tools, behind `super_agent.swarms_enabled`; no Studio swarm card yet)
- [Roadmap](../roadmap.md)
