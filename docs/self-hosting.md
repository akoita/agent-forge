# Run Agent Forge on your own server

One Linux machine with Docker runs the whole service. You send it a task and your last commit. An agent works on it in a sandbox, your check runs on a clean copy, and the verified patch comes back.

```mermaid
flowchart LR
    You["agent-forge submit<br/>or any HTTP client"] -->|"last commit + task"| Service
    subgraph Machine["Your machine"]
        Service["Agent Forge service<br/>(holds the model key)"] -->|starts one per run| Sandbox["Sandbox container<br/>(no key, no network)"]
    end
    Service -->|model calls| Model["Your model provider<br/>or a local model"]
    Service -->|verified patch| You
```

Nothing else is needed: no database server, no account and no cloud provider. The service listens on `127.0.0.1` only.

## What you need

- Linux, or WSL 2 on Windows, with an account that can run `docker info`. Use your own account, not root.
- [Docker Engine](https://docs.docker.com/engine/install/) with the Compose plugin, Git, and Python 3.11+ with `venv`.
- A model key. A free [Gemini key](https://aistudio.google.com/apikey) works. For a model on your own machine, see [Use a local model](#use-a-local-model).

## Start it

```bash
git clone https://github.com/akoita/agent-forge.git && cd agent-forge
echo "GEMINI_API_KEY=your-key" >> .env
scripts/self-host.sh
```

The first start downloads or builds two images and can take several minutes. It ends with `Agent Forge answers on http://127.0.0.1:8000`.

The script creates a client key and writes it to `.env`, which Git ignores. Run the script again after you change `.env` or update Agent Forge. It keeps what is there.

## Send a task

In the same folder, install the command and try it on a demo project with one failing test:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e . -e packages/agent-forge-cloud
export AGENT_FORGE_LOCAL_CLIENT_KEY="$(sed -n 's/^AGENT_FORGE_LOCAL_CLIENT_KEY=//p' .env)"

bash examples/new-buggy-app.sh   # creates /tmp/buggy-app
agent-forge submit --repo /tmp/buggy-app --apply \
  --task "Make the health check return 200 with status ok" \
  --verify-command "python3 -m unittest"
```

You see the run go from `accepted` to `completed`, then:

```text
Verified: `python3 -m unittest` passed on a clean checkout with the patch applied.
Changed: app.py
Patch: run_816eea5605a1413d.patch
Applied to your files. Nothing is committed.
```

For your own project, change `--repo`, `--task` and `--verify-command`. Three things to know:

- **Only the last commit is sent.** Uncommitted changes, ignored files and history stay with you.
- **Without `--apply`, your files do not change.** Read the saved patch, then run `git apply <file>`.
- **Sandboxes have no network.** If the check downloads packages, add `AGENT_FORGE_SANDBOX_NETWORK_MODE=registries` to `.env` and run `scripts/self-host.sh` again. That allows reading from package registries only.

### From another program

Any HTTP client can do the same. With `curl` and `jq`, from the project's folder:

```bash
API=http://127.0.0.1:8000
KEY="X-Agent-Forge-API-Key: $AGENT_FORGE_LOCAL_CLIENT_KEY"

URI=$(git archive --format=tar.gz HEAD | curl -s "$API/v1/sources" -H "$KEY" --data-binary @- | jq -r .uri)
RUN=$(curl -s "$API/v1/runs" -H "$KEY" -H "Content-Type: application/json" -d '{
  "schema_version": "agent-forge-run-request-v1",
  "client": {"name": "my-script", "request_id": "1"},
  "profile": {"id": "thorough"},
  "task": {"instruction": "Make the health check return 200", "verify_command": "python3 -m unittest"},
  "source": {"kind": "upload", "uri": "'"$URI"'"}
}' | jq -r .run_id)

curl -s "$API/v1/runs/$RUN" -H "$KEY" | jq .status              # repeat until "completed"
curl -s "$API/v1/runs/$RUN/report" -H "$KEY" | jq -j .patch | git apply
```

An upload is used once and expires after an hour. The [hosted service guide](hosted-service.md#4-exercise-the-api) covers event streams, receipts, cancelling, and conversations with approvals.

### From another computer

Open an SSH tunnel, and the service stays closed to everyone else:

```bash
ssh -N -L 8000:127.0.0.1:8000 you@your-server
```

Then use `agent-forge submit` on your computer, with the client key from the server's `.env`. To offer the service on a network instead, put a reverse proxy with TLS in front of it. The service itself speaks plain HTTP.

## Use a local model

Any server with an OpenAI-compatible API works, such as Ollama or vLLM on the same machine. Put this in `.env` instead of a key:

```text
AGENT_FORGE_AGENT_DEFAULT_PROVIDER=openai-compatible
AGENT_FORGE_AGENT_DEFAULT_MODEL=your-model-name
AGENT_FORGE_PROVIDERS_OPENAI_COMPATIBLE_BASE_URL=http://127.0.0.1:11434/v1
```

## Look after it

| To | Do |
| --- | --- |
| See what it is doing | `docker compose logs -f agent-forge-service` |
| Stop it | `docker compose stop agent-forge-service` |
| Update it | `git pull && scripts/self-host.sh` |
| Cap what one run may spend | `AGENT_FORGE_AGENT_MAX_COST_USD=0.50` in `.env`, then `scripts/self-host.sh` |
| Use another port | `AGENT_FORGE_PORT=8100` in `.env`, then `scripts/self-host.sh` and `agent-forge submit --server http://127.0.0.1:8100` |
| Change who may use it, and how many runs a day | `~/.agent-forge/self-host/clients.toml`, then `docker compose restart agent-forge-service` ([settings](hosted-service.md#client-registry)) |
| Back it up | Copy `.env` and `~/.agent-forge/self-host` |

It starts again with Docker after a reboot. A run that was going when the service died starts over. Finished runs keep their files under `~/.agent-forge/self-host`, which nothing deletes for you.

## When something fails

| You see | Do |
| --- | --- |
| `Docker does not answer` | Start Docker. If `docker info` says permission denied, [add your account to the `docker` group](https://docs.docker.com/engine/install/linux-postinstall/) and sign in again |
| `add a model key to .env` | Add one line such as `GEMINI_API_KEY=...` to `.env` |
| `container … is unhealthy` | `docker compose logs agent-forge-service`. `address already in use` means another program has port 8000: set `AGENT_FORGE_PORT` |
| `invalid service API key` | Run the `export AGENT_FORGE_LOCAL_CLIENT_KEY` line again in this shell |
| `Coding task not verified` | The check failed on the agent's change, or it changed nothing. Run your check in a fresh clone: it must work with only committed files |
| `client has reached the daily run limit` | Raise `max_runs_per_day` in `clients.toml` and restart |

## What it is not

- **For one owner.** The service can start containers, which gives it the same power as root on this machine. Do not give a client key to someone you do not trust.
- **Not tried** with Docker Desktop, rootless Docker or macOS.
- **Alpha.** CI runs this page on a fresh Ubuntu machine with a scripted model.
