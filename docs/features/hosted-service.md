# Hosted execution service

Authenticated FastAPI service (`/v1/runs`) with per-client policy enforcement, SQLite fenced leases, SSE event streaming, and per-run Docker sandboxes (`available`).

## What it does

- Runs coding tasks (`task.instruction` plus `task.verify_command`, checked on a clean checkout) or report jobs (`profile.report_schema`).
- Accepts `POST /v1/runs` jobs (`upload`, `archive_uri`, or opted-in `local_path`) with `Idempotency-Key` deduplication.
- Takes a project's files as an upload (`POST /v1/sources`), so a client needs no access to the server's disk. `agent-forge submit` sends the last commit and brings the verified patch back.
- Authenticates requests against `service.clients_path` (`clients.toml`) and enforces allowed profiles, report schemas, source kinds, and active/daily quotas before enqueuing.
- Persists run state, fenced worker leases, and reports in SQLite WAL (`<service.root_dir>/runs.db`) and recovers expired leases automatically.
- Returns a receipt of each finished run: changed files, commands, the independent check, tokens and cost (`GET /v1/runs/{run_id}/receipt`).
- Holds conversations: several messages in one folder, where a person allows or denies destructive actions (`/v1/conversations`, off by default; [guide](../hosted-service.md#7-hold-a-conversation-with-approvals)).
- Streams resumable `run-event-v1` events over paginated JSON or Server-Sent Events (`GET /v1/runs/{run_id}/events`).

## Where it runs

Single-tenant Linux/Docker host (`scripts/self-host.sh`, which uses `docker-compose.yml`, or `agent-forge serve`). Requires the `agent-forge-cloud` package (`pip install -e packages/agent-forge-cloud`, plus its `[gcs]` extra for `gs://` sources and `[redis]` for Redis; [ADR-048](../adr/048-core-and-cloud-package-split.md)).

## How to use it

[Run Agent Forge on your own server](../self-hosting.md) starts it in Docker and sends a first task. Without containers:

```bash
export GEMINI_API_KEY="..."
export AGENT_FORGE_LOCAL_CLIENT_KEY="..."
agent-forge serve --host 127.0.0.1 --port 8000

curl -X POST http://127.0.0.1:8000/v1/runs \
  -H "Content-Type: application/json" \
  -H "X-Agent-Forge-API-Key: $AGENT_FORGE_LOCAL_CLIENT_KEY" \
  -d @request.json
```

See the [hosted service guide](../hosted-service.md#4-exercise-the-api) for `clients.toml` and a coding-task `request.json`.

## How to test it

```bash
pytest tests/cloud -k service -v
python3 scripts/self_host_smoke.py   # follows the self-hosting guide, with a scripted model
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| CLI server | `agent-forge serve` | Start FastAPI/Uvicorn worker process |
| CLI client | `agent-forge submit` | Send the last commit and a task, get the patch |
| HTTP API | `GET /healthz`, `POST /v1/sources`, `POST /v1/runs`, `GET /v1/runs/{id}`, `POST /v1/runs/{id}/cancel`, `GET /v1/runs/{id}/report`, `/receipt`, `/logs`, `/events` | Submit, monitor, stream, and cancel runs |
| HTTP API | `POST /v1/conversations`, `GET` and `DELETE /v1/conversations/{id}`, `/turns`, `/approvals/{id}`, `/diff` | Hold a conversation and answer its approvals |
| Python SDK | `agent_forge_cloud.service.client.HostedServiceClient` | Typed async client |

## Limits

- `docker-compose.yml` mounts `/var/run/docker.sock` and is strictly **single-tenant**.
- Multi-tenant scheduling and billing are out of scope for core and belong in an external control plane.

## Related

- [Run Agent Forge on your own server](../self-hosting.md)
- [Hosted service guide](../hosted-service.md)
- [Threat model](../security/threat-model.md)
- Run API schemas: the service serves them at `/openapi.json`
