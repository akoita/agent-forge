# Hosted Service Guide

> How to run, secure, and operate Agent Forge as a long-running hosted service.

## What Hosted Mode Adds

Hosted mode turns Agent Forge from a local CLI into a continuously running FastAPI service that accepts versioned job requests from external clients such as Proof-of-Audit:

- accept `POST /v1/runs` submissions from authenticated clients
- persist machine-readable status and report artifacts for polling clients
- execute each run inside the existing Docker sandbox model
- enforce client-level policy, quota, and audit requirements at the service edge

## Architecture And Trust Boundaries

```mermaid
graph TD
    Client["External Client<br/>(Proof-of-Audit, CI job, internal platform)"]
    API["Hosted API<br/>(FastAPI + auth/policy checks)"]
    Queue["Queue / Worker"]
    Sandbox["Per-run Docker Sandbox"]
    LLM["LLM Provider API"]
    Artifacts["Persistent Service Root<br/>(sources, audit log, reports, run metadata)"]

    Client --> API
    API --> Queue
    Queue --> Sandbox
    Sandbox --> LLM
    API --> Artifacts
    Sandbox --> Artifacts
```

Trust boundaries to keep explicit (see [Threat Model](security/threat-model.md) for ranked abuse paths):

- Clients are untrusted until authenticated by API key.
- Hosted policy checks run before a run is enqueued.
- Sandboxes remain the execution boundary for repository inspection and tool use.
- LLM provider credentials stay in the host environment, never inside client payloads.
- Audit logs and run artifacts live on persistent storage outside ephemeral workers.

### Trust Model & Single-Tenant Boundary

`docker-compose.yml` mounts `/var/run/docker.sock` into the service container so it can launch per-run sandbox containers. Because access to the Docker daemon socket grants root-equivalent control over the host, that topology is **single-tenant and local-development only**.

Multi-tenant isolation (untrusted tenants sharing a control plane, remote sandbox scheduling, and per-tenant billing) is out of scope for `agent-forge` core and belongs in an external control plane such as `agent-forge-cloud`.

Every per-run sandbox is hardened by default (`cap_drop=["ALL"]`, `--init`, `no-new-privileges`, read-only rootfs, `/tmp` `noexec`, `--network none`, CPU/RAM/PID cgroup limits, and `sanitize_sandbox_env` credential stripping). Bubblewrap adds `--clearenv` and `--remount-ro /` for local runs, but lacks cgroup limits and is disqualified for shared hosted use; see [ADR 005](adr/005-hosted-sandbox-backend.md).

### Installation Extras

The core package (`agent-forge`) installs no server code. The hosted service, control plane and system specs live in the separate `agent-forge-cloud` package ([ADR-048](adr/048-core-and-cloud-package-split.md)). From a checkout:

```bash
pip install -e . -e packages/agent-forge-cloud   # Hosted server (`agent-forge serve`), control plane, system specs
pip install -e "packages/agent-forge-cloud[gcs]"  # Google Cloud Storage (`gs://` source URIs)
pip install -e "packages/agent-forge-cloud[redis]"  # Redis queue backend
```

## Deployment Topology

The current hosted deployment model uses a long-running `agent-forge serve` process, access to Docker for per-run sandboxes, persistent disk for `service.root_dir` and `~/.agent-forge/runs`, and optional Redis for queue-backed execution.

Checked-in deployment artifacts: `Dockerfile.service`, `docker-compose.yml`, `Dockerfile.extension`, and `docker-compose.extensions.yml`. `Dockerfile.extension` installs extension distributions via the `EXTENSIONS` build arg, and `docker-compose.extensions.yml` runs multiple persona-bound instances. `.github/workflows/deploy-dev.yml` deploys the hosted service to the dev GCE VM on push to `main` when the `DEV_DEPLOY_ENABLED` repository variable is `true`, and always via `workflow_dispatch`.

### Multi-Instance Mode

Multiple instances can run concurrently behind a load balancer, each bound to a specific **persona** (agent profile):

```bash
agent-forge serve --port 8001 --persona reentrancy-only --instance-id agent-01
agent-forge serve --port 8002 --persona access-control-only --instance-id agent-02
agent-forge serve --port 8003 --persona full-spectrum --instance-id agent-03
```

- **`--persona`**: binds the instance to a profile from the registry and validates it at startup. The health endpoint reports the persona's capabilities and LLM provider.
- **`--instance-id`**: isolates the workspace under `{service.root_dir}/{instance-id}/` so instances sharing a disk never collide on sources, audit logs, or run artifacts.
- Both flags are optional; omitting them preserves single-instance behavior.

## Deploy With Extensions

### 1. Build An Extension-Aware Image

```bash
docker build -f Dockerfile.extension \
  --build-arg EXTENSIONS="agent-forge-proof-of-audit" \
  -t agent-forge-poa:latest .
```

Pass space-separated distributions to `EXTENSIONS` to install multiple extensions. The build runs `agent-forge extensions list` so packaging or `entry_points` errors fail fast. The build context includes `examples/` for testing local packages.

### 2. Verify Discovery Inside The Container

```bash
docker run --rm agent-forge-poa:latest agent-forge extensions list
```

Confirm the output lists the expected profiles, tools, prompts, and workflows.

### 3. Start The Multi-Instance Topology

```bash
export AGENT_FORGE_EXTENSIONS="agent-forge-proof-of-audit"
docker compose -f docker-compose.yml -f docker-compose.extensions.yml up --build
```

The override starts `agent-reentrancy` (`8001`), `agent-access-control` (`8002`), and `agent-full-spectrum` (`8003`), each with its own `/var/lib/agent-forge` volume sharing Redis.

### 4. Forward Provider Credentials

Export only the provider API keys your personas require before running compose (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`).

## GitHub Actions Dev Deployment

`.github/workflows/deploy-dev.yml` deploys to the dev GCE VM using Workload Identity Federation and `gcloud compute ssh --tunnel-through-iap`. It runs in two cases:

- **Push to `main`:** only when the repository variable `DEV_DEPLOY_ENABLED` is `true`. Otherwise the job is skipped, not failed.
- **Manual `workflow_dispatch`:** always, with an optional `ref` input.

Leave `DEV_DEPLOY_ENABLED` unset while the dev GCP project has no billing account. Auth then fails with `Consumer 'projects/<n>' has been suspended`. To turn push deploys back on after billing is restored:

```bash
gh variable set DEV_DEPLOY_ENABLED --body true --repo akoita/agent-forge
```

`DEV_DEPLOY_ENABLED` is a repository variable, not a `dev` environment variable, because a job-level `if` cannot read environment variables.

Required configuration on the `dev` GitHub environment:

| Kind | Name | Purpose / Example |
| --- | --- | --- |
| Secret | `GCP_WORKLOAD_IDENTITY_PROVIDER` | Full Workload Identity Provider resource for GitHub Actions |
| Secret | `GCP_SERVICE_ACCOUNT` | Service account email used for deploy authentication |
| Variable | `DEV_GCP_PROJECT` | `agent-forge-dev` |
| Variable | `DEV_GCP_ZONE` | `europe-west1-b` |
| Variable | `DEV_GCP_VM_NAME` | `agent-forge-dev-vm` |
| Variable | `DEV_DEPLOY_SCRIPT_PATH` | `/opt/agent-forge-deploy.sh` |
| Variable | `DEV_DEPLOY_HEALTHCHECK_URL` | `http://localhost:8080/healthz` |

Operational contract: the VM must expose `DEV_DEPLOY_SCRIPT_PATH`, `iap.googleapis.com` must be enabled with `roles/iap.tunnelResourceAccessor` and `roles/compute.osAdminLogin` on the deploy service account, and direct external-IP SSH from GitHub runners is not supported.

## Hosted Configuration

```toml
[service]
host = "127.0.0.1"
port = 8000
root_dir = "~/.agent-forge/service"
healthcheck_path = "/healthz"
auth_enabled = true
api_key_header = "X-Agent-Forge-API-Key"
clients_path = "~/.agent-forge/service/clients.toml"
allow_local_path_sources = false
max_source_size_bytes = 50_000_000
lease_ttl_seconds = 300.0
recovery_interval_seconds = 5.0
```

Relevant settings:

- `service.root_dir`: hosted data root for extracted sources, SQLite run state (`runs.db`), and audit logs
- `service.healthcheck_path`: readiness endpoint used by load balancers and compose health checks
- `service.auth_enabled`: enforces API-key authentication on `/v1/runs*`, `/v1/systems*`, `/v1/system-runs*`, and `/v1/control-plane*` before request validation or lookup (anonymous callers receive `401`)
- `service.clients_path`: TOML registry describing external clients and their policy limits
- `service.allow_local_path_sources`: global safety switch for colocated `local_path` submissions
- `service.max_source_size_bytes`: upper bound on accepted source material size
- `service.lease_ttl_seconds`: active worker lease duration (`AGENT_FORGE_SERVICE_LEASE_TTL_SECONDS`)
- `service.recovery_interval_seconds`: background sweep interval for undispatched or lease-expired runs (`AGENT_FORGE_SERVICE_RECOVERY_INTERVAL_SECONDS`)

For versioned multi-agent system deployments, canary/rollback workflows, RBAC roles, and host-brokered secret leases, see the [Managed Multi-Agent Control Plane Guide](control-plane.md).

### Run Persistence, Idempotency & Recovery

Hosted runs persist ownership, status, idempotency keys, fenced worker leases, and authoritative reports in `<service.root_dir>/runs.db` (SQLite WAL mode):

- Supply `Idempotency-Key` as a header or `RunRequest.idempotency_key`: identical replays return the original run without re-enqueueing or consuming quota; key reuse with a different payload returns `409 Conflict`.
- On startup and every `service.recovery_interval_seconds`, the service recovers failed-dispatch (`accepted`/`pending`), queued, and lease-expired `running` runs.
- Stale workers holding an expired lease token are fenced out at finalization.

### Client Registry

Hosted auth and policy rules live outside repo config in `service.clients_path`:

```toml
[clients.proof-of-audit-auditor]
api_key_env = "POA_SERVICE_API_KEY"
allowed_profiles = ["proof-of-audit-solidity-v1"]
allowed_report_schemas = ["proof-of-audit-report-v1"]
allowed_source_kinds = ["archive_uri", "local_path"]
max_active_runs = 1
max_runs_per_day = 5
allow_local_path = true
```

Export required secrets (`GEMINI_API_KEY`, `POA_SERVICE_API_KEY`) in the host environment. For `gs://` `archive_uri` inputs, the hosted runtime identity must have read access to the target GCS bucket or objects.

## Local Development Workflow

### 1. Build Sandbox Support

```bash
make build-sandbox
```

### 2. Prepare Client Policy

Create `~/.agent-forge/service/clients.toml` with one client entry, then export the API key it names:

```toml
[clients.local-dev]
api_key_env = "AGENT_FORGE_LOCAL_CLIENT_KEY"
allowed_profiles = ["thorough"]
allowed_report_schemas = ["generic-report-v1"]
allowed_source_kinds = ["git_repository", "local_path"]
allow_local_path = true
max_active_runs = 1
max_runs_per_day = 25
```

```bash
export AGENT_FORGE_LOCAL_CLIENT_KEY="local-dev-secret"
export AGENT_FORGE_SERVICE_AUTH_ENABLED=true
export AGENT_FORGE_SERVICE_ALLOW_LOCAL_PATH_SOURCES=true   # only for local_path sources
```

Local paths need both `allow_local_path = true` for the client and `service.allow_local_path_sources = true` for the server.

### 3. Start Dependencies

```bash
docker compose up -d redis
```

The checked-in compose deployment sets `AGENT_FORGE_SERVICE_AUTH_ENABLED=true` and `AGENT_FORGE_SERVICE_CLIENTS_PATH=/var/lib/agent-forge/service/clients.toml`. Set these explicitly when running outside compose.

### 4. Run The Hosted Service

```bash
# Single-instance mode (default)
agent-forge serve --host 127.0.0.1 --port 8000

# Multi-instance mode bound to one profile
agent-forge serve --host 0.0.0.0 --port 8001 --persona thorough --instance-id agent-01

# Or start via compose
docker compose up agent-forge-service
```

### 5. Exercise The API

Submit runs via `HostedServiceClient` (`agent_forge_cloud.service.client`), `ProofOfAuditHostedClient` (`plugins.proof_of_audit.client`), or HTTP:

A request runs one of two kinds of job.

| Job | Set in the request | The run succeeds when | Result at `/report` |
| --- | --- | --- | --- |
| Coding task | `task.instruction` and `task.verify_command` | The command passes on a clean checkout with the patch applied | `agent-forge-task-result-v1` with `patch` and `verification` |
| Report | `profile.report_schema` | The agent writes valid JSON to `.agent-forge/report.json` | The report |

Save a coding task as `request.json`:

```json
{
  "schema_version": "agent-forge-run-request-v1",
  "client": {"name": "local-dev", "request_id": "req-001"},
  "profile": {"id": "thorough"},
  "task": {
    "instruction": "Fix the failing /health check to return 200 OK",
    "verify_command": "python -m pytest -q"
  },
  "source": {"kind": "local_path", "uri": "/absolute/path/to/repo"}
}
```

The API key identifies the client, so `client.service_id` is optional. If you send it, it must match the client named in `clients.toml`.

For a report job, drop `task` and set `"profile": {"id": "thorough", "report_schema": "generic-report-v1"}`. The client must list that schema in `allowed_report_schemas`. Coding tasks skip that check.

A report job can also say where to look. `source.entry` names a file, module or symbol to start from. `target` describes what the run covers: a free-form `kind` and up to 20 `attributes` (strings, numbers or booleans), which the profile's extension interprets. The service adds them to the prompt and to a report that names no target.

```json
"source": {"kind": "local_path", "uri": "/absolute/path/to/repo", "entry": "src/api/app.py"},
"target": {"kind": "service", "attributes": {"base_url": "https://staging.example.com"}}
```

Requests from v1 clients that send `source.entry_contract` or top-level `target` fields such as `network` are still accepted; the service maps them to `entry` and `attributes`.

```bash
curl -X POST http://127.0.0.1:8000/v1/runs \
  -H "Content-Type: application/json" \
  -H "X-Agent-Forge-API-Key: $AGENT_FORGE_LOCAL_CLIENT_KEY" \
  -d @request.json
```

The response has `run_id` and `status: "accepted"`. Poll `GET /v1/runs/$RUN_ID` until `status` is `completed` or `failed`. A failed run explains itself in `error.message`, including model errors and failed checks.

Apply a coding task's patch to your checkout:

```bash
curl -s "http://127.0.0.1:8000/v1/runs/$RUN_ID/report" \
  -H "X-Agent-Forge-API-Key: $AGENT_FORGE_LOCAL_CLIENT_KEY" | jq -r .patch | git apply
```

### 6. Stream Run Events (JSON Pagination Or SSE)

`GET /v1/runs/{run_id}/events` reads from the same `RunEventStream` journal used by `agent-forge events <run_id>`:

```bash
# Paginated JSON page starting from the beginning
curl "http://127.0.0.1:8000/v1/runs/$RUN_ID/events?after_seq=-1&limit=100" \
  -H "X-Agent-Forge-API-Key: $AGENT_FORGE_LOCAL_CLIENT_KEY"

# Resumable SSE stream after event id 12
curl -N "http://127.0.0.1:8000/v1/runs/$RUN_ID/events?follow=true" \
  -H "Accept: text/event-stream" \
  -H "Last-Event-ID: 12" \
  -H "X-Agent-Forge-API-Key: $AGENT_FORGE_LOCAL_CLIENT_KEY"
```

SSE frames carry `id: <seq>`, `event: <type>`, and `data: <StreamEvent JSON>` (`schema_version: "run-event-v1"`). Passing `Last-Event-ID` or `?after_seq=N` replays missed events without duplicates or gaps.

### 7. Cancel A Run

```bash
curl -X POST "http://127.0.0.1:8000/v1/runs/$RUN_ID/cancel" \
  -H "X-Agent-Forge-API-Key: $AGENT_FORGE_LOCAL_CLIENT_KEY"
```

`POST /v1/runs/{run_id}/cancel` enforces API-key auth (`401`) and client ownership (`403` for another client's run, `404` for unknown `run_id`), persists `status="cancelled"` in SQLite, trips `CancellationToken`, stops active sandbox containers, and removes ephemeral sources under `<service.root_dir>/sources/`.

## Operations And Debugging

### Health Checks

`GET /healthz` returns readiness and persona metadata (without `--persona`/`--instance-id`, extra fields default to `null`/`[]`):

```json
{
  "status": "ok",
  "service_root": "/var/lib/agent-forge/service/agent-01",
  "queue_backend": "memory",
  "sandbox_image": "agent-forge-sandbox:latest",
  "instance_id": "agent-01",
  "persona": "reentrancy-only",
  "capabilities": ["reentrancy"],
  "llm_provider": "gemini"
}
```

### Artifact Locations

- `<service.root_dir>/sources/<run_id>/` — extracted source material
- `<service.root_dir>/audit/events.jsonl` — client accept/deny/run lifecycle audit log
- `~/.agent-forge/runs/<run_id>/` — persisted run metadata, tool events, `stream.jsonl`, and summaries
- `.agent-forge/report.json` — machine-readable workspace output artifact

### Common Failure Modes

- `unauthorized`: missing or invalid hosted API key, or missing provider API key
- `policy_denied`: client requested a disallowed profile, report schema, or source kind
- `quota_exceeded`: active-run or daily-run limit reached
- `source_fetch_failed`: submitted source URI could not be resolved, downloaded, or extracted
- `sandbox_execution_failed`: run reached the sandbox but failed during execution
- `report_generation_failed`: run ended `VERIFICATION_FAILED` after contract evaluation and bounded remediation without writing `.agent-forge/report.json`
- `report_invalid_json`: `report.json` exists but contains malformed JSON
- `report_schema_invalid`: `report.json` fails required fields or extension schema validation

### Extension Deployment Troubleshooting

- `agent-forge extensions list` is empty inside the container: confirm `EXTENSIONS` installs an `agent_forge.extensions` entry point.
- Profile lookup fails for `--persona`: verify the extension publishes `agent_forge.profiles` and the profile `id` matches `--persona`.
- Workflow or prompt files are missing: ensure the wheel includes `profiles/`, `prompts/`, and `workflows/`.
- Local path resolution fails: verify exported `Path` entry points resolve relative to the installed package, not the source checkout.

#### Completion Contract & Report Validation

Hosted runs resolve their `CompletionContract` from the active profile/extension (`plugins.proof_of_audit.contracts:build_poa_completion_contract` for Proof-of-Audit profiles) or fall back to `artifact_report_contract`. When the agent stops without a valid `.agent-forge/report.json`, `react_loop` evaluates `JsonArtifactClause` and injects a bounded remediation prompt (`max_remediation_attempts = 1`). Remaining failures map to `VERIFICATION_FAILED` with `report_generation_failed`, `report_invalid_json`, or `report_schema_invalid`.

### Rollout Guidance

- Keep hosted auth enabled in any shared environment.
- Start with a single trusted client and tight quotas.
- Validate `main` CI plus service PR CI before promoting a new image.
- Roll out config and `clients.toml` changes together so auth and policy stay aligned.
- Monitor `events.jsonl` (client identity, origin, request/run IDs, profile ID, submit time, lifecycle status, failure reason) to confirm live traffic behavior.
