# Managed Multi-Agent Control Plane

The Agent Forge Control Plane deploys, versions, isolates, and dispatches declarative [system.yaml](system-spec.md) manifests across tenant boundaries and service restarts ([Issue #253](https://github.com/akoita/agent-forge/issues/253), [ADR-031](adr/031-multi-agent-cloud-platform-and-super-agent.md)).

> [!WARNING]
> **Runs are simulated by default.** `create_app` builds the control plane without an
> executor, so every dispatch runs the stub simulator. No model is called and no check
> runs. The execution response then carries `simulated: true` and `outcome: "simulated"`,
> `result.verified_rate` is `0.0`, and `agent-forge deploy run --wait` prints a notice.
> `--live` does not change this. Real execution is planned in Milestone 22. See
> [status](status.md).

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
agent-forge deploy promote multi-agent-delivery
agent-forge deploy rollback multi-agent-delivery
```

Run the cloud canary check locally or against a staging URL:

```bash
python3 scripts/canary_control_plane.py --in-process
python3 scripts/canary_control_plane.py --url "$AGENT_FORGE_CONTROL_PLANE_URL"
```
