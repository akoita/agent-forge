# Declarative Multi-Agent System Specification (`system.yaml`)

Define single-agent and multi-agent topologies declaratively in `system.yaml` (schema `agent-forge.io/v1alpha1`), validate graph and security policies statically, and run local dry-run simulations before cloud deployment.

> [!WARNING]
> **`agent-forge system run` simulates unless you supply a real worker and check.**
> Without a `worker_fn` plus a `verifier_fn` or `verify_command`, the stub simulator
> completes each step. The report then has `simulated: true`, `outcome: "simulated"`,
> `verified_rate: 0.0` and `contract_passed: false`. The topology check is reported in
> `simulated_rate` and `simulation_passed`, and the CLI prints `SIMULATED`, not `PASS`.

| Report field | Simulated run | Real worker and check |
| --- | --- | --- |
| `simulated` | `true` | `false` |
| `outcome` | `simulated` | `verified` or `failed` |
| `verified_rate` | `0.0` | share of verified steps |
| `contract_passed` | `false` | `eval_contract` met |
| `simulation_passed` | `eval_contract` met by simulated steps | `false` |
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
```

`--live` exits with an error for now. The CLI has no real worker, so a live run would still be simulated. Use `agent-forge super run` to run a model on a goal.

## Python & TypeScript SDKs

- **Python SDK (`agent_forge_cloud.systems`):** `SystemBuilder`, `single_agent_system`, `load_system_spec`, `parse_system_yaml`, `validate_system`, `build_execution_plan`, `simulate_system`.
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
