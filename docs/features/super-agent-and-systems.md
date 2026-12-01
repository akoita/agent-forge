# Super-Agent orchestration and declarative systems

Project-level Router–Worker ticket orchestration (`agent-forge super`) and declarative multi-agent topologies (`agent-forge system`) (`partial`).

## What it does

- **Super-Agent (`agent-forge super`):** Routes user requests via `IntakeRouter` and an admission matrix (`guarded`, `strict`, `auto`) into a persistent `TicketLedger`, dispatches parallel worktree workers, verifies candidates, and integrates passing branches (`--auto-integrate`).
- **No-change tickets:** When a worker returns an empty patch, the Super-Agent runs the verify command on the unchanged base revision. If it passes, the ticket is marked `integrated` with `verification_reason: already_satisfied`, because earlier work already did the job. Otherwise the ticket retries, then goes to the inbox.
- **No verify command:** When neither a verify command nor a verifier is set, a changed ticket goes straight to `ready_for_review` with `verification_reason: unverified`. It does not retry or wait in the inbox. Automatic and bulk integration skip it; you integrate it by name after you review the diff.
- **Studio Ticket Board & Inbox:** Plans goals into tickets, runs them with workers, shows live state and a "Next step" hint, and lets you review diffs, decide Inbox items, cancel tickets, and integrate. See [Use it in Studio](#use-it-in-studio).
- **Declarative `system.yaml` (`agent_forge.systems`):** Validates `agent-forge.io/v1alpha1` multi-agent graphs (cycles, reachability, secrets, egress rules, budgets), computes topological execution stages, and runs local dry-run simulations.

## Where it runs

- **Available locally:** `agent-forge super`, `agent-forge system`, Studio Ticket Board (`/workspace/super/*`), Python `SystemBuilder` (`agent_forge.systems`), and TypeScript `SystemBuilder` (`apps/studio/src/sdk/systemSdk.ts`).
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

Open the Super-Agent panel from the Studio top bar. Planning a goal only creates tickets; workers start when you choose **Run tickets**.

```mermaid
flowchart LR
  A[Plan tickets] -->|question?| Q[Ask the Agent instead]
  A --> B[Queued]
  B -->|Run tickets| C[Working → Checking]
  C -->|check passes| D[Ready: Checked]
  C -->|no check set| U[Ready: Unchecked]
  C -->|check fails twice| I[Needs you: Run again or Cancel]
  I -->|Run again| B
  D -->|Review diff, Integrate checked| E[Merged]
  U -->|Review diff, Integrate on the card| E
  E -->|unblocks dependent tickets| B
```

1. Under **New goal**, enter a goal with several parts, for example `1. Add subtract() to calc.py` and `2. Add a test for it`. Choose **Plan tickets**.
2. Under **Check each change**, enter a command, for example `python -m pytest -q`, or choose **Use pytest -q**. The field shows whether a check is set. An empty field falls back to `super_agent.verify_command` from `agent-forge.toml`; with neither, changes arrive marked **Unchecked**.
3. Choose **Run tickets**. Workers use the provider and model selected in the Agent panel, run in Docker sandboxes, and the board refreshes until they finish.
4. For each ticket under **Ready for review**, choose **Review diff**. Merge checked tickets with **Integrate checked**, and an unchecked ticket with **Integrate** on its card. Studio never integrates on its own.
5. Run again for tickets that waited on a dependency. A dependent ticket runs only after the ticket it depends on is integrated.

The board groups tickets by what they need: **Needs you**, **In progress**, **Ready for review**, **Queued**, then collapsed **Merged** and **Stopped** lanes. A bar above it shows the same counts at a glance.

When a check fails twice, the ticket waits under **Waiting for your answer**. **Run again** gives the worker another try; **Cancel ticket** drops it. A ticket that needs approval to run offers **Allow** instead.

Studio holds back an input that reads as a single question, such as `what insight?`, and offers **Ask the Agent** or **Create ticket anyway**. Use **Cancel** on a ticket to drop it; its Inbox items close with it.

If a run fails, the banner above the board shows the reason, such as a missing API key or no running Docker daemon.

## How to test it

```bash
pytest tests/unit/test_super_agent.py tests/unit/test_super_agent_dispatcher.py tests/unit/test_super_agent_surfaces.py tests/unit/test_studio_super_dispatch.py tests/unit/test_system_spec.py tests/eval/test_super_agent_eval.py -v
(cd apps/studio && npx vitest run src/__tests__/SuperAgentPanel.test.tsx)
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| Super-Agent CLI | `agent-forge super route \| status \| inbox \| resolve \| integrate` | Ticket ledger and worktree worker dispatch |
| Systems CLI | `agent-forge system validate \| plan \| run` | Validate, plan, and dry-run `system.yaml` |
| Companion HTTP API | `GET /workspace/super/state`, `GET /workspace/super/ticket/{id}/diff`, `POST /workspace/super/route \| dispatch \| inbox/resolve \| integrate`, `POST /workspace/super/ticket/{id}/cancel` | Studio Ticket Board integration |

## Limits

- Status is `partial`: local Super-Agent orchestration and `system.yaml` validation and planning are shipped and tested deterministically. Live-model evidence is one two-ticket smoke run on Claude Haiku 5.5 and Sonnet 5.5 (2026-11-30); there is no benchmark yet. See [status](../status.md).
- `agent-forge system run` and every control-plane dispatch (`agent-forge deploy run`, `#253`) run the stub simulator unless a real worker and check are supplied. Reports say `outcome: simulated` and never claim verification. Real control-plane execution is planned in Milestone 22; the Admin Console (`#254`) is paused.

## Related

- [System spec (`system.yaml`)](../system-spec.md)
- [ADR-031: Multi-Agent Cloud Platform & Super-Agent](../adr/031-multi-agent-cloud-platform-and-super-agent.md)
- [RFC-005: Super-Agent Project Orchestration](../rfcs/005-super-agent-project-orchestration.md)
- [RFC-006: Super-Agent as a Session Supervisor](../rfcs/006-super-agent-session-supervisor.md) (accepted, not yet implemented)
- [Roadmap](../roadmap.md)
