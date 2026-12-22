# Harbor adapter

Run Agent Forge as an agent in [Harbor](https://pypi.org/project/harbor/), so you can run Terminal-Bench and similar benchmarks through the generic runner contract without custom glue. This page is for maintainers who reproduce or extend benchmark runs.

## How it works

```mermaid
flowchart LR
    H["harbor run"] -->|"instruction, environment"| A["AgentForgeHarborAgent\n(host process)"]
    A -->|"run_agent_task()"| R["Agent Forge ReAct loop"]
    R -->|"model calls (API key stays on host)"| M["LLM provider or deterministic oracle"]
    R -->|"tool calls"| S["HarborEnvironmentSandbox"]
    S -->|"exec / upload / download"| C["Task container\n(/workspace -> task workdir)"]
    H -->|"tests/test.sh"| V["Harbor verifier -> reward"]
    C --> V
```

- Agent Forge runs in the Harbor process on the host. Only tool calls enter the task container, so provider API keys never reach it.
- On start, the sandbox links `/workspace` to the container's working directory (for example `/app`). File tools stay inside `/workspace`, and shell commands run there.
- Harbor's verifier, not Agent Forge, decides the reward. The run is not graded twice.
- Each trial writes `agent/agent-forge-result.json` and fills Harbor's agent context with tokens, cost, and reproduction metadata.

| Module | Purpose |
| --- | --- |
| `agent.py` | `AgentForgeHarborAgent`, the Harbor `BaseAgent`. Imports Harbor. |
| `run.py` | `run_in_environment()`, budgets, metadata, and the deterministic `OracleLLM`. No Harbor import. |
| `sandbox.py` | `HarborEnvironmentSandbox`, an Agent Forge `Sandbox` over a Harbor environment. No Harbor import. |
| `smoke_task/` | A one-file Harbor task for checking the adapter end to end. |

## Prerequisites

- Python 3.12 or later, because Harbor requires it.
- Docker, or another Harbor environment backend.
- Agent Forge and Harbor installed in the same environment, with the shell in the repository root so `plugins.harbor_adapter` imports:

```bash
pip install -e ".[dev]" "harbor>=0.27"
```

## Run the smoke task with the deterministic oracle

The oracle calls no model. It uploads the task's `solution/` to `/solution` and makes one `run_shell` call: `bash /solution/solve.sh`.

```bash
T=$PWD/plugins/harbor_adapter/smoke_task
harbor run -p "$T" \
  --agent plugins.harbor_adapter.agent:AgentForgeHarborAgent \
  --model agent-forge/oracle \
  --ak oracle_task_dir="$T" \
  -o jobs --job-name af-oracle-smoke -y
```

Expected result: `Trials 1`, `Exceptions 0`, `Mean 1.000`. `oracle_task_dir` must point at a single task directory, so the oracle mode is for smoke checks, not datasets.

## Run with a live model

This spends provider credits. Pass an Agent Forge model profile from `agent-forge.toml` and set that provider's key:

```bash
export GEMINI_API_KEY=...   # the key the profile's provider needs
harbor run -p plugins/harbor_adapter/smoke_task \
  --agent plugins.harbor_adapter.agent:AgentForgeHarborAgent \
  --model gemini-4-hydrogen \
  --ak max_iterations=30 --ak max_cost_usd=0.50 \
  -o jobs --job-name af-live-smoke -y
```

To run a benchmark, replace `-p <task>` with Harbor's dataset option, for example `-d terminal-bench@2.0`. Pin the dataset version in any published report.

## Agent options

Pass options as `--ak key=value`.

| Option | Default | Meaning |
| --- | --- | --- |
| `max_iterations` | `50` | ReAct turn budget |
| `max_tokens` | `1000000` | Token budget per trial |
| `max_cost_usd` | none | Spend cap per trial |
| `command_timeout_seconds` | `600` | Cap for each shell command |
| `oracle_task_dir` | none | Task directory, required with `--model agent-forge/oracle` |
| `spend_ledger` | none | Ledger file that caps total spend across trials and jobs |
| `spend_cap_usd` | none | Total cap for `spend_ledger`; needs `max_cost_usd` |
| `isolate_git_history` | `false` | Hide Git commits that `HEAD` cannot reach while the agent runs |

Harbor enforces its own agent timeout from `task.toml` by cancelling the trial.

## Cap total spend across trials

`max_cost_usd` caps one trial. To cap a whole benchmark campaign, give every job the same ledger file and cap:

```bash
harbor run -d terminal-bench@2.0 \
  --agent plugins.harbor_adapter.agent:AgentForgeHarborAgent \
  --model anthropic-haiku55 \
  --ak max_cost_usd=0.15 \
  --ak spend_ledger=$HOME/bench/ledger.json --ak spend_cap_usd=5 \
  -o jobs --job-name tb2-haiku -y
```

```mermaid
sequenceDiagram
    participant T as Trial
    participant L as Ledger file (flock)
    participant M as Model
    T->>L: reserve max_cost_usd
    L-->>T: grant min(request, cap - committed)
    T->>M: run with the granted cap
    T->>L: settle with the real cost
```

- Each live trial reserves its `max_cost_usd` before the first model call. Near the end of the budget it gets only what is left.
- When less than $0.005 is left, the trial fails at start with `Spend cap reached`, and no model is called.
- The cap is fixed when the file is created. A later job may lower it, never raise it.
- A trial that crashes keeps its full reservation counted, so the ledger errs on spending less.
- The agent checks its cap after each model call, so one trial can overshoot its grant by at most one call.
- The ledger uses `fcntl.flock`, so it works for parallel trials on one POSIX host, not across machines.

## Hide later Git history

Some benchmark images ship the full upstream clone, so the fixing commit is reachable with `git log --all`. Pass `--ak isolate_git_history=true` to stop that:

1. Before the run, the adapter copies `.git` to the host, then deletes every ref except the branch `HEAD` is on, and prunes what `HEAD` cannot reach.
2. The agent runs and sees only `HEAD` and its ancestors.
3. After the run, the adapter puts the pruned objects back, without touching `HEAD`, the index or branches, so a verifier can still check out files from later commits.

The result records `git_history.commits_before` and `commits_visible`. The trial fails at start if refs still reach commits beyond `HEAD`, and fails at the end if an original ref is still unreadable. Rerun such a trial: its grade would be wrong.

## Recorded metadata

Every trial records these fields under `agent_result.metadata` in Harbor's `result.json`:

| Field | Example |
| --- | --- |
| `harness_version`, `harness_commit` | `0.8.0`, full git SHA of the Agent Forge checkout |
| `model_profile`, `provider`, `model_id` | `gemini-4-hydrogen`, `gemini`, `gemini-4-hydrogen` |
| `reasoning` | `reasoning_effort`, `thinking_mode`, `thinking_budget_tokens`, `thinking_level` |
| `sandbox` | `backend: harbor`, `environment_type: docker`, `workdir: /app`, `network_enabled` |
| `budget` | `max_iterations`, `max_tokens`, `max_cost_usd`, `max_duration_seconds` |
| `run_state`, `iterations`, `tool_calls`, `error` | `completed`, `2`, `1`, `null` |

Tokens and cost go into `n_input_tokens`, `n_cache_tokens`, `n_output_tokens`, and `cost_usd`. Cost uses the profile's per-million rates when set, otherwise the vendored pricing table.

## Limits

- File tools reach only `/workspace`. Shell commands can reach the rest of the container, as the task allows.
- If the container already has a `/workspace` that is not the task workdir, the trial fails at start with `Could not map /workspace`.
- Interactive terminal sessions are not supported in Harbor environments yet.
- `harness_commit` is `unknown` when Agent Forge is installed from a wheel, not from a git checkout.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `ModuleNotFoundError: plugins` | Run `harbor` from the repository root. |
| `Missing credential variable ... for model profile` | Export the key named in the error. The trial fails before any tool call. |
| `The deterministic oracle needs oracle_task_dir` | Add `--ak oracle_task_dir=<task dir>` with a `solution/solve.sh`. |
| `LiteLLM could not resolve model` warning | Expected. Harbor passes the Agent Forge profile name through unchanged. |

## Tests

```bash
pytest tests/unit/test_harbor_adapter_plugin.py -v
```

The unit tests use a host-backed fake environment and need neither Docker nor Harbor. The agent-class test runs only when Harbor is installed.
