# Declarative Multi-Agent System Specification (`system.yaml`)

Define single-agent and multi-agent topologies declaratively in `system.yaml` (schema `agent-forge.io/v1alpha1`), validate graph and security policies statically, and run local dry-run simulations before cloud deployment.

> [!WARNING]
> **`agent-forge system run` simulates by default.** Add `--live` to run real agents.
> A simulated report has `simulated: true`, `outcome: "simulated"`,
> `verified_rate: 0.0` and `contract_passed: false`; the CLI prints `SIMULATED`, not `PASS`.

| Report field | Simulated run (default) | `--live` |
| --- | --- | --- |
| `simulated` | `true` | `false` |
| `outcome` | `simulated` | `verified` or `failed` |
| `verified_rate` | `0.0` | share of verified agents |
| `contract_passed` | `false` | `eval_contract` met |
| `simulation_passed` | `eval_contract` met by simulated steps | not set |
| CLI exit code | `0` when `simulation_passed` | `0` when `contract_passed` |

## Architecture Overview

```mermaid
flowchart LR
    YAML["system.yaml / SDK\n(SystemBuilder, systemSdk.ts)"] --> Schema["Pydantic v2 Schema\n(agent-forge.io/v1alpha1)"]
    Schema --> Validator["Static Validator\n(Cycles, Reachability, Secrets, Egress, Budgets)"]
    Validator --> Plan["Execution Planner\n(Topological Stages + Mermaid)"]
    Plan --> Sim["Local Dry-Run Simulator\n(WorktreeManager + SuperAgentDispatcher)"]
    Plan --> Cloud["Managed Cloud Control Plane\n(Milestone 18 #253-#254)"]
```

## Quick Start CLI

```bash
# Validate topology, memory/MCP bindings, budgets, and security policies
agent-forge system validate examples/systems/multi-agent-coding.yaml

# Compute concurrent topological stages or export Mermaid diagram
agent-forge system plan examples/systems/multi-agent-coding.yaml --output-format mermaid

# Dry-run the declared system locally on isolated Git worktrees
agent-forge system run examples/systems/single-agent.yaml \
  --goal "Fix health endpoint" --repo . --dry-run

# Run real agents on a scratch copy of the repo; --apply writes the verified patch back
export GEMINI_API_KEY=...
agent-forge system run examples/systems/single-agent.yaml \
  --goal "Fix health endpoint" --repo . --live --apply
```

## Live runs on your machine

`--live` runs the system with the same executor as the [control plane](control-plane.md#live-runs), on this machine:

1. The committed files of `--repo` (at `HEAD`) are copied into a scratch workspace. Uncommitted changes are left out.
2. Each agent becomes a ticket; edges are dependencies. Each runs with its declared model, tools, sandbox, approval mode and budget.
3. Each patch is checked on a clean checkout in an offline sandbox (the agent's `verify_command`, else `eval_contract.verify_command`), then merged in dependency order.
4. The report lists each agent's state, the merged patch and the tokens and cost used.

| Rule | What happens |
| --- | --- |
| Keys | An agent gets a provider key only if it declares it under `secrets` (`env_var: GEMINI_API_KEY`), read from your environment. Otherwise the run stops before any model call and names the variable. Keys never enter a sandbox. |
| Your repository | Not modified, unless `--apply` and the contract passed. The patch must apply cleanly. |
| Workspace | Removed after the run; `--keep-workspace` keeps it and prints the path. |
| Not supported live | Agents that bind MCP servers or extensions fail the run, as in the control plane. |

From Python: `await run_system(spec, goal=..., repo=..., live=True, apply=False)` from `agent_forge_cloud.systems`.

## Python & TypeScript SDKs

- **Python SDK (`agent_forge_cloud.systems`):** `SystemBuilder`, `single_agent_system`, `load_system_spec`, `parse_system_yaml`, `validate_system`, `build_execution_plan`, `simulate_system`, `run_system`.
- **TypeScript SDK (`apps/studio/src/sdk/systemSdk.ts`):** `SystemBuilder`, `singleAgentSystem`, `validateSystemSpec`, `serializeSystemJson`.

## Static Validation Rules

| Check Code | Trigger Condition |
| --- | --- |
| `TOPOLOGY_CYCLE` | Directed `handoff` / `delegate` / `verify` cycle detected |
| `UNREACHABLE_AGENT` | Agent cannot be reached from `entry_agent` or enabled triggers |
| `MISSING_MCP_BINDING` | Agent binds an MCP server missing from `mcp_servers` |
| `MISSING_MEMORY_NAMESPACE` | Agent references an undeclared memory namespace |
| `CONFLICTING_TOOL_POLICY` | Tool appears in both `allow_tools` and `deny_tools` |
| `HARDCODED_SECRET` | Credential-like literal in instructions, labels, or MCP config |
| `INVALID_EGRESS_DOMAIN` | `localhost`, IP literal, or malformed egress rule (`egress_proxy.validate_egress_domain`) |
| `CONFLICTING_EGRESS_POLICY` | Non-empty `allowed_egress_domains` with `network_enabled: false` |
| `UNSAFE_EGRESS_APPROVAL` | Unrestricted egress (`network_enabled: true`, empty allowlist) with `approvals.mode: auto` |
| `UNSAFE_SCOPE_GLOB` | `scope_globs` entry escapes the workspace or targets `.git` |
| `BUDGET_EXCEEDS_SYSTEM` | Agent token/cost/duration limit exceeds system budget |

## Examples

- Single-agent baseline: [`examples/systems/single-agent.yaml`](../examples/systems/single-agent.yaml)
- Multi-agent router–worker–verifier topology: [`examples/systems/multi-agent-coding.yaml`](../examples/systems/multi-agent-coding.yaml)
- Production deployment, canary/rollback, RBAC, and isolation: [Managed Multi-Agent Control Plane](control-plane.md)
