# Managed Multi-Agent Control Plane

The Agent Forge Control Plane deploys, versions, isolates, and dispatches declarative [system.yaml](system-spec.md) manifests across tenant boundaries and service restarts ([Issue #253](https://github.com/akoita/agent-forge/issues/253), [ADR-031](adr/031-multi-agent-cloud-platform-and-super-agent.md)).

> [!NOTE]
> **`--dry-run` (the default) simulates; `--live` runs real agents.** A live dispatch
> runs every agent of the deployed revision as a worker with its declared model,
> tools, sandbox, approval mode and budget, and checks each patch independently in an
> offline sandbox. A dry run still uses the stub simulator: no model is called, and the
> response carries `simulated: true` and `outcome: "simulated"`.

## Architecture

```mermaid
flowchart LR
    CLI["agent-forge deploy CLI / HTTP Client"] -->|"/v1/systems & /v1/system-runs"| Auth["API Key Auth + RBAC\n(viewer, operator, deployer, admin)"]
    Auth --> Policy["Policy & Quota Gate\n(system.yaml validate, egress, secrets, tokens/USD)"]
    Policy --> DB["SQLite ControlPlaneStore\n(revisions, deployments, executions, events)"]
    Policy --> Queue["Durable Async Dispatcher\n(idempotency keys + fencing leases)"]
    Queue --> Broker["HostSecretBroker\n(short-lived host leases; scrubbed worker env)"]
    Broker --> Sandbox["Per-Tenant Isolated Workspace\n(tenants/{tenant}/workspaces/{exec_id})"]
```

## RBAC Roles

Configure roles and per-tenant bounds in `service.clients_path` (`clients.toml`). Roles are hierarchical:

| Role | Allowed Actions |
| --- | --- |
| `viewer` | `GET /v1/systems*`, `GET /v1/system-runs/{id}`, `GET /v1/control-plane/*` |
| `operator` | All `viewer` actions plus `dispatch` and `cancel` executions |
| `deployer` | All `operator` actions plus `deploy`, `promote`, and `rollback` |
| `admin` | Full tenant access |

When `service.auth_enabled = true`, tenant identity is derived strictly from the authenticated client policy; unauthenticated `X-Agent-Forge-Tenant` headers are ignored.

## Isolation, Secrets & Quotas

- **Per-tenant workspaces:** Every execution runs under `{service.root_dir}/tenants/{tenant_id}/workspaces/{execution_id}` with path containment checks.
- **Host-brokered secrets:** `SecretRef` entries must declare `scope: host_only` and match `allowed_secret_env_vars` when configured. Leases resolve only on the host, expire on TTL, revoke immediately on completion/cancellation, and are stripped from `worker_env`.
- **Network egress ceiling:** Agents with `network_enabled: true` are checked against `allowed_egress_domains`.
- **Quotas & durability:** `max_systems`, `max_concurrent_system_runs`, `max_daily_tokens`, and `max_daily_spend_usd` are enforced before enqueueing. Dispatches support `Idempotency-Key`, atomic worker leases, and automatic recovery on restart.

## Live runs

`create_app` wires `SystemRunExecutor` (`agent_forge_cloud.service.system_executor`) as the control plane's executor. For a dispatch with `dry_run: false` it:

1. Makes the run's workspace a git repository (empty, or seeded by a `workspace_seeder`).
2. Turns each agent into a ticket. Edges become dependencies; an agent's `verify_command` becomes its own check, and `eval_contract.verify_command` checks the others.
3. Admits tickets under the guarded policy and the system's token budget.
4. Runs each ticket with a `SubagentTicketWorker` built from that agent's `model`, `tools`, `sandbox`, `approvals` and `budget`.
5. Verifies each patch on a clean checkout in an offline sandbox, then merges it into the workspace in dependency order.

```mermaid
flowchart LR
    Dispatch["dispatch (dry_run: false)"] --> Tickets["one ticket per agent
(edges = dependencies)"]
    Tickets --> Worker["SubagentTicketWorker
(agent model, tools, sandbox, budget)"]
    Worker --> Verify["verify_patch_independently
(offline sandbox)"]
    Verify -->|passed| Merge["merge into workspace main"]
    Verify -->|failed| Retry["retry once, then failed"]
```

| Rule | What happens |
| --- | --- |
| Provider key | Comes only from a broker lease for a secret the agent declares (for example `env_var: ANTHROPIC_API_KEY`). An agent with no such secret fails the run before any model call. |
| Sandboxes | Workers and checks start offline, with no host toolchains and an empty environment. `network_enabled` agents still need approval at admission. |
| Approvals | A live run has no one to ask: `prompt` denies destructive steps, `auto` allows them, `deny` refuses them. |
| Tools | Built-in tools only, filtered by `builtin`, `allow_tools` and `deny_tools`. An agent that binds MCP servers or extensions fails the run. |
| Budgets | A ticket starts only when its token budget still fits the system's `max_total_tokens`, and while spend is under `max_total_cost_usd`. Cached input counts as a tenth of a token. `max_wall_clock_seconds` bounds the run. |
| Quotas | The dispatch reserves the system's budget. When the run ends, its real tokens and cost replace the reservation in `max_daily_tokens` and `max_daily_spend_usd`. |
| Cancel | Cancelling a running execution stops its workers at once and revokes its leases. |
| Recovery | A run whose worker died is reclaimed when its lease expires and runs again from its workspace. |

The result carries `outcome` (`verified` or `failed`), per-agent `steps`, the merged `patch`, and `usage` (`tokens`, `cost_usd`).

## REST API & CLI

| Endpoint | Method | Purpose |
| --- | --- | --- |
| `/v1/systems` | `POST` / `GET` | Deploy immutable revision (`replace` or `canary`) or list tenant systems |
| `/v1/systems/{name}/revisions` | `GET` | List immutable revisions newest-first |
| `/v1/systems/{name}/promote` | `POST` | Promote active canary revision to stable |
| `/v1/systems/{name}/rollback` | `POST` | Roll back stable routing (previous or `--revision`) |
| `/v1/systems/{name}/dispatch` | `POST` | Dispatch durable run (`202`, supports `Idempotency-Key` and `track`) |
| `/v1/system-runs/{id}` | `GET` | Poll execution state and result |
| `/v1/system-runs/{id}/cancel` | `POST` | Cancel execution and revoke leases |
| `/v1/control-plane/events` | `GET` | Read tenant-scoped governance events |

```bash
export AGENT_FORGE_CONTROL_PLANE_URL=http://127.0.0.1:8000
export AGENT_FORGE_API_KEY=...

agent-forge deploy apply examples/systems/multi-agent-coding.yaml
agent-forge deploy apply examples/systems/multi-agent-coding.yaml --strategy canary --canary-weight 20
agent-forge deploy run multi-agent-delivery --goal "Add health endpoint" --track canary --wait
agent-forge deploy run multi-agent-delivery --goal "Add health endpoint" --live --wait   # real agents
agent-forge deploy promote multi-agent-delivery
agent-forge deploy rollback multi-agent-delivery
```

Run the cloud canary check locally or against a staging URL:

```bash
python3 scripts/canary_control_plane.py --in-process
python3 scripts/canary_control_plane.py --url "$AGENT_FORGE_CONTROL_PLANE_URL"
```
