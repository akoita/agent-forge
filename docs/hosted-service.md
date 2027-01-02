# Hosted Service Guide

> The HTTP API and settings of the Agent Forge service. To start it on your own machine, follow [Run Agent Forge on your own server](self-hosting.md).

## What Hosted Mode Adds

Hosted mode turns Agent Forge from a local CLI into a continuously running FastAPI service that accepts versioned job requests from external clients such as a CI job:

- accept `POST /v1/runs` submissions from authenticated clients
- persist machine-readable status and report artifacts for polling clients
- execute each run inside the existing Docker sandbox model
- enforce client-level policy, quota, and audit requirements at the service edge

## Architecture And Trust Boundaries

```mermaid
graph TD
    Client["External Client<br/>(CI job, script, internal platform)"]
    API["Hosted API<br/>(FastAPI + auth/policy checks)"]
    Queue["Queue / Worker"]
    Sandbox["Per-run Docker Sandbox"]
    LLM["LLM Provider API"]
    Artifacts["Persistent Service Root<br/>(sources, audit log, reports, run metadata)"]

    Client --> API
    API --> Queue
    Queue --> Sandbox
    Queue --> LLM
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

`docker-compose.yml` mounts `/var/run/docker.sock` into the service container so it can launch per-run sandbox containers next to it. Those mount folders by their path on the host, so the service's data folder has the same path inside and outside the container. Because access to the Docker daemon socket grants root-equivalent control over the host, that topology is **single-tenant only**.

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

The current hosted deployment model uses a long-running `agent-forge serve` process, access to Docker for per-run sandboxes, and persistent disk for `service.root_dir` and `~/.agent-forge/runs`.

Checked-in deployment artifacts: `Dockerfile.service` and `docker-compose.yml`, which [`scripts/self-host.sh`](self-hosting.md) sets up and CI runs, and `Dockerfile.extension`, and `docker-compose.extensions.yml`. `Dockerfile.extension` installs extension distributions via the `EXTENSIONS` build arg, and `docker-compose.extensions.yml` is an example of several persona-bound instances.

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
  --build-arg EXTENSIONS="your-extension" \
  -t agent-forge-extensions:latest .
```

Pass space-separated distributions to `EXTENSIONS` to install multiple extensions. The build runs `agent-forge extensions list` so packaging or `entry_points` errors fail fast. The build context includes `examples/` for testing local packages.

### 2. Verify Discovery Inside The Container

```bash
docker run --rm agent-forge-extensions:latest agent-forge extensions list
```

Confirm the output lists the expected profiles, tools, prompts, and workflows.

### 3. Start The Multi-Instance Topology

`docker-compose.extensions.yml` shows three instances on ports `8001` to `8003`, each bound to one persona. Treat it as a starting point: its personas come from an extension you must supply, and it keeps data in named volumes, where sandboxes cannot reach it. Before you run tasks with it, give each instance a data folder with the same path on both sides, as `docker-compose.yml` does.

### 4. Forward Provider Credentials

Export only the provider API keys your personas require before running compose (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY`, `MISTRAL_API_KEY`, `MOONSHOT_API_KEY`).

## Dev Deployment

There is no automatic dev deployment. [Run it on your own server](self-hosting.md), on any Linux host with Docker.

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
approval_timeout_seconds = 900.0
conversation_idle_seconds = 1800.0
```

Relevant settings:

- `service.root_dir`: hosted data root for extracted sources, SQLite run state (`runs.db`), and audit logs
- `service.healthcheck_path`: readiness endpoint used by load balancers and compose health checks
- `service.auth_enabled`: enforces API-key authentication on `/v1/runs*`, `/v1/conversations*`, `/v1/systems*`, `/v1/system-runs*`, and `/v1/control-plane*` before request validation or lookup (anonymous callers receive `401`)
- `service.clients_path`: TOML registry describing external clients and their policy limits
- `service.allow_local_path_sources`: global safety switch for colocated `local_path` submissions
- `service.max_source_size_bytes`: upper bound on accepted source material size
- `service.lease_ttl_seconds`: active worker lease duration (`AGENT_FORGE_SERVICE_LEASE_TTL_SECONDS`)
- `service.approval_timeout_seconds`: how long a [conversation](#7-hold-a-conversation-with-approvals) waits for an answer before it refuses the action (`AGENT_FORGE_SERVICE_APPROVAL_TIMEOUT_SECONDS`, default 900)
- `service.conversation_idle_seconds`: idle time before a conversation's sandbox stops; its folder and history stay (`AGENT_FORGE_SERVICE_CONVERSATION_IDLE_SECONDS`, default 1800)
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
[clients.ci-job]
api_key_env = "CI_JOB_SERVICE_KEY"
allowed_profiles = ["thorough"]
allowed_report_schemas = ["generic-report-v1"]
allowed_source_kinds = ["upload"]
max_active_runs = 1
max_runs_per_day = 5
```

Export required secrets (`GEMINI_API_KEY`, `CI_JOB_SERVICE_KEY`) in the host environment. For `gs://` `archive_uri` inputs, the hosted runtime identity must have read access to the target GCS bucket or objects.

## Local Development Workflow

### 1. Get The Sandbox Image

```bash
agent-forge sandbox-image
```

It downloads the image that matches this version, or builds it.

### 2. Prepare Client Policy

Create `~/.agent-forge/service/clients.toml` with one client entry, then export the API key it names:

```toml
[clients.local-dev]
api_key_env = "AGENT_FORGE_LOCAL_CLIENT_KEY"
allowed_profiles = ["thorough"]
allowed_report_schemas = ["generic-report-v1"]
allowed_source_kinds = ["upload", "local_path"]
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

### 3. Run The Hosted Service

```bash
# Single-instance mode (default)
agent-forge serve --host 127.0.0.1 --port 8000

# Multi-instance mode bound to one profile
agent-forge serve --host 0.0.0.0 --port 8001 --persona thorough --instance-id agent-01
```

### 4. Exercise The API

Submit runs via `agent-forge submit`, `HostedServiceClient` (`agent_forge_cloud.service.client`), or HTTP.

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

**Sources.** `source.kind` says where the files come from:

| Kind | `source.uri` |
| --- | --- |
| `upload` | The address `POST /v1/sources` returned. Its body is a `tar.gz` of the files, for example from `git archive --format=tar.gz HEAD`. Only the client that sent it can use it, once, within an hour. At most 10 wait per client, each within `service.max_source_size_bytes`, packed and unpacked. A `.git` folder, or a link that leaves the source, is refused |
| `local_path` | A folder on the server. Off by default |
| `archive_uri` | A `.zip` or `.tar.gz`, such as `gs://bucket/source.zip` |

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

Read what any finished run did, whether it completed, failed or was cancelled:

```bash
curl -s "http://127.0.0.1:8000/v1/runs/$RUN_ID/receipt" \
  -H "X-Agent-Forge-API-Key: $AGENT_FORGE_LOCAL_CLIENT_KEY"
```

The receipt lists changed files, commands with their exit codes, the independent check, tokens, estimated cost and duration. It comes from the run's journal, not from what the model says. A `409` means the run has not finished (`run_not_completed`) or ended before the agent started (`run_never_started`).

### 5. Stream Run Events (JSON Pagination Or SSE)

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

### 6. Cancel A Run

```bash
curl -X POST "http://127.0.0.1:8000/v1/runs/$RUN_ID/cancel" \
  -H "X-Agent-Forge-API-Key: $AGENT_FORGE_LOCAL_CLIENT_KEY"
```

`POST /v1/runs/{run_id}/cancel` enforces API-key auth (`401`) and client ownership (`403` for another client's run, `404` for unknown `run_id`), persists `status="cancelled"` in SQLite, trips `CancellationToken`, stops active sandbox containers, and removes ephemeral sources under `<service.root_dir>/sources/`.

### 7. Hold A Conversation With Approvals

A conversation keeps one folder and one history over several messages. When the agent wants to do something destructive, it waits for your answer. The design is in [RFC-014](rfcs/014-hosted-conversations-with-approvals.md).

Turn it on for a client in `clients.toml`. The service also needs `auth_enabled = true`:

```toml
allow_conversations = true
max_conversations = 3
```

Open one from a project's folder, then send a message. The client needs `upload` in `allowed_source_kinds` and `general` in `allowed_profiles`:

```bash
API=http://127.0.0.1:8000/v1/conversations
KEY="X-Agent-Forge-API-Key: $AGENT_FORGE_LOCAL_CLIENT_KEY"

URI=$(git archive --format=tar.gz HEAD | curl -s http://127.0.0.1:8000/v1/sources -H "$KEY" --data-binary @- | jq -r .uri)
ID=$(curl -s -X POST "$API" -H "$KEY" -H "Content-Type: application/json" -d '{
  "client": {"name": "my-app", "request_id": "1"},
  "profile": {"id": "general"},
  "source": {"kind": "upload", "uri": "'"$URI"'"},
  "access_level": "boundary"
}' | jq -r .conversation_id)

curl -s -X POST "$API/$ID/turns" -H "$KEY" -H "Content-Type: application/json" \
  -d '{"message": "Remove the unused files"}'
```

Poll `GET $API/$ID`. When the turn's status is `waiting_for_approval`, show `pending_approvals` to a person: the tool, its full arguments and the reason. Send their answer with the `digest` of the action they saw:

```bash
curl -s "$API/$ID" -H "$KEY" | jq '.pending_approvals[0]'
curl -s -X POST "$API/$ID/approvals/$APPROVAL_ID" -H "$KEY" -H "Content-Type: application/json" \
  -d "{\"decision\": \"allow\", \"digest\": \"$DIGEST\"}"
```

| Route | Purpose |
| --- | --- |
| `GET $API/$ID/diff` | The changes since the start, as a git patch. Text files that are not UTF-8 are not exact |
| `GET $API/$ID/turns/1/receipt` | What turn 1 changed, ran and cost |
| `POST $API/$ID/turns/1/cancel` | Stop turn 1 |
| `DELETE $API/$ID` | End the conversation and delete its folder and history |

- **Access levels:** `boundary` asks before destructive commands. `review` asks before every command and edit.
- **Refused without asking:** opening the network, pushing, pull requests, and writes into editor or git folders. An answer never widens the sandbox.
- **Your app must ask a person.** The service cannot tell who answered: whoever holds the API key can.
- **Limits:** each turn counts as a run in `max_active_runs` and `max_runs_per_day`.

| Answer | Meaning |
| --- | --- |
| `403` | The client has no `allow_conversations`, or authentication is off |
| `404` | Unknown conversation, or another client's |
| `409 turn_running` | Wait for the turn, or cancel it |
| `409 digest_mismatch` | The digest is not the one of this action. Read the pending action again |
| `409 approval_not_pending` | Already answered, expired or cancelled |

After a restart or a crash of the service, a turn that was running shows `interrupted`. Send the next message to go on: the agent sees the steps that had finished. This also holds after a cancelled turn. Files that a turn changed stay changed.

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
- `sandbox_execution_failed`: run reached the sandbox but failed during execution, or passed the cost or time limit (`max_cost_usd`, `max_duration_seconds`) in the server's `[agent]` config. A run stopped by the cost limit is not `retryable`
- `report_generation_failed`: run ended `VERIFICATION_FAILED` after contract evaluation and bounded remediation without writing `.agent-forge/report.json`
- `report_invalid_json`: `report.json` exists but contains malformed JSON
- `report_schema_invalid`: `report.json` fails required fields or extension schema validation

### Extension Deployment Troubleshooting

- `agent-forge extensions list` is empty inside the container: confirm `EXTENSIONS` installs an `agent_forge.extensions` entry point.
- Profile lookup fails for `--persona`: verify the extension publishes `agent_forge.profiles` and the profile `id` matches `--persona`.
- Workflow or prompt files are missing: ensure the wheel includes `profiles/`, `prompts/`, and `workflows/`.
- Local path resolution fails: verify exported `Path` entry points resolve relative to the installed package, not the source checkout.

#### Completion Contract & Report Validation

Hosted runs resolve their `CompletionContract` from the active profile/extension or fall back to `artifact_report_contract`. When the agent stops without a valid `.agent-forge/report.json`, `react_loop` evaluates `JsonArtifactClause` and injects a bounded remediation prompt (`max_remediation_attempts = 1`). Remaining failures map to `VERIFICATION_FAILED` with `report_generation_failed`, `report_invalid_json`, or `report_schema_invalid`.

### Rollout Guidance

- Keep hosted auth enabled in any shared environment.
- Start with a single trusted client and tight quotas.
- Validate `main` CI plus service PR CI before promoting a new image.
- Roll out config and `clients.toml` changes together so auth and policy stay aligned.
- Monitor `events.jsonl` (client identity, origin, request/run IDs, profile ID, submit time, lifecycle status, failure reason) to confirm live traffic behavior.
