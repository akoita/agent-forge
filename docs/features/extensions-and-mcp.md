# Extensions, MCP, and model qualification

Runtime extension discovery, external MCP tool integration, isolated Git worktree helpers, host credential storage, and live model qualification (`available`).

## What it does

- **Extensions SDK (`agent_forge.extensions`):** Discovers Python entry points (`agent_forge.extensions`, `profiles`, `tools`, `prompts`, `workflows`) and scaffolds new extension packages via `init-extension`.
- **MCP client (`agent_forge.tools.mcp`):** Connects to `stdio` and Streamable `http` MCP servers, registers `mcp__<server>__<tool>` definitions, and guards calls with `ApprovalGate` and circuit breakers.
- **Model qualification (`agent_forge.llm`):** Probes capabilities, validates live API connectivity and coding fixes, and benchmarks profiles in sandboxes.
- **Worktrees & Host Auth:** Manages run branches (`agent-forge worktrees`) and stores host-only service tokens (`~/.agent-forge/credentials.json`, mode `0600`) for host-brokered `git_push` and MCP auth.

## Where it runs

Local CLI and hosted service runtime; extension packages live outside `agent_forge/*` (for example `plugins/cloud_deploy/`, `plugins/evm_foundry/`, `plugins/proof_of_audit/`). The [Harbor adapter](../../plugins/harbor_adapter/README.md) (`plugins/harbor_adapter/`) runs Agent Forge as a Harbor agent so public benchmarks such as Terminal-Bench can drive the runner contract.

## How to use it

```bash
agent-forge extensions list
agent-forge init-extension my-extension
agent-forge mcp list
agent-forge models list
agent-forge models validate gemini-4-hydrogen --live
agent-forge models capabilities --probe
agent-forge worktrees list --repo .
agent-forge auth status
```

## How to test it

```bash
pytest tests/unit/test_extension_discovery.py tests/unit/test_mcp_client.py tests/unit/test_model_qualification.py tests/unit/test_auth_and_git_push.py -v
python3 scripts/check_boundaries.py
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| Extensions | `agent-forge extensions list`, `agent-forge init-extension` | Discover and scaffold extensions |
| MCP | `agent-forge mcp list`, `agent-forge mcp inspect` | Inspect configured MCP servers |
| Models | `agent-forge models list \| validate \| benchmark \| capabilities` | List, qualify and benchmark profiles |
| Worktrees & Auth | `agent-forge worktrees list \| cleanup \| integrate`, `agent-forge auth status \| login \| logout \| import-gh` | Manage worktrees and host tokens |

## Limits

- Core `agent_forge/*` packages must stay domain-agnostic (`scripts/check_boundaries.py` fails on domain vocabulary leakage).
- External MCP tools never receive blanket trust; each invocation routes through `ApprovalGate`.

## Related

- [Extending Agent Forge](../extending.md)
- [Engineering guide: Add an extension or profile](../engineering/add-extension-or-profile.md)
- [Configuration](../configuration.md)
