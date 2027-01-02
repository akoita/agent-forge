# Python SDK

Use Agent Forge as a library: run a verified coding task from your own Python program, and swap the sandbox, the session store or the model loop without forking. Stability rules: [ADR-042](../adr/042-public-python-api.md).

## What it does

- `Agent` runs a task on a repository and returns a `RunResult`.
- With `verify_command`, the agent works on a scratch copy and the command runs on a clean checkout with the agent's patch. Your repository is not modified.
- Every name in `agent_forge.__all__` is covered by a compatibility test.

```mermaid
flowchart LR
    Host["Your program"] --> Agent["agent_forge.Agent"]
    Agent --> Loop["Model loop\n(react_loop)"]
    Loop --> Model["LLMProvider"]
    Loop --> Sandbox["Sandbox"]
    Loop --> Store["SessionStore → RunJournal"]
    Agent --> Result["RunResult\n(state, verified, patch)"]
```

## First run

You need Python 3.11+, Git, a [sandbox](../getting-started.md#set-up-a-sandbox) and one model key. A free [Gemini key](https://aistudio.google.com/apikey) works. Agent Forge is not on PyPI yet.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install git+https://github.com/akoita/agent-forge
export GEMINI_API_KEY="your-key"   # or ANTHROPIC_API_KEY, OPENAI_API_KEY…
agent-forge doctor                 # names anything still missing
```

Save this as `fix.py`, with the path of a Git repository that has a failing test and the command that runs its tests:

```python
from agent_forge import Agent

agent = Agent()
result = agent.run_sync(
    "Make the failing test pass.",
    repo="path/to/repo",
    verify_command="pytest -q",
)
print(result.verified)
```

`python fix.py` prints `True` when your command passed on a clean copy with the agent's change. Nothing else is printed while it works, and a free model can take several minutes; set `AGENT_FORGE_LOGGING_LEVEL=INFO` to follow the steps. On `False`, a warning says why.

## How to use it

```python
agent = Agent(provider="anthropic", model="claude-haiku-5-5", max_cost_usd=0.10)
result = agent.run_sync("Make the failing test pass.", repo="path/to/repo", verify_command="pytest -q")
print(result)         # how it ended, why, and what it cost
print(result.patch)   # the verified change as a Git patch, for you to apply
```

Without `provider`, `Agent()` uses the first provider whose key is set, Gemini first. A key comes from the provider's environment variable or `agent-forge auth`. Runs use the configured sandbox (native or Docker) unless you pass your own. Use `await agent.run(...)` inside an event loop, or the one-off `agent_forge.run(task, repo=..., verify_command=...)`.

Settings start from `load_config()`: your user config, the project's `agent-forge.toml` and `AGENT_FORGE_*` variables. Pass `config=ForgeConfig(...)` to start from code instead.

For a task whose result is files, pass `outputs=["out/report.md"]` with `verify_command`. The run is checked on those files instead of a patch, and `result.artifacts` maps each path to its bytes. See [Tasks whose result is files](verified-coding-runs.md#tasks-whose-result-is-files).

Pass `protected_paths=["tests"]` with `verify_command` to fail a run that changes the tests it is judged by. See [Protect the check](check-integrity.md).

Pass `spec="docs/product/change.md"` to judge the run by an approved spec, whose checks the agent cannot change. See [Run against an approved spec](change-specs.md).

For app features (your own functions as tools, and more), see [SDK building blocks for apps](sdk-building-blocks.md).

### `RunResult`

| Field | Meaning |
| --- | --- |
| `state` | `completed`, `verification_failed`, `failed`, `timeout`, `paused` or `cancelled` |
| `verified`, `patch` | The verify command passed on a clean checkout, and the change it checked |
| `artifacts` | Declared output files and their bytes, for runs with `outputs` |
| `message`, `error` | The model's last reply, and why the run stopped if it did not complete |
| `iterations`, `total_tokens`, `cost_usd` | Usage, with the agents this run called |
| `delegated` | The runs of [other agents](agent-teams.md) this one called |
| `run` | The full `AgentRun` |
| `waiting_approval` | The action a paused run waits for, with [`wait_for_approval=True`](waiting-approvals.md) |

### The three seams

| Seam | Interface | Replace it with |
| --- | --- | --- |
| Model loop | `react_loop(run, llm, tools, sandbox, ...)` | `Agent(react_loop_fn=...)`, same signature |
| Execution sandbox | `Sandbox` ABC: `start`, `exec`, `read_file`, `write_file`, `stop`, `is_alive` | `Agent(sandbox_factory=lambda config: MySandbox())` |
| Durable session log | `SessionStore.open_journal(run_id) -> RunJournal` | `Agent(session_store=FileSessionStore("runs/"))` or a subclass |

Also replaceable: the model client (`provider_factory=lambda provider, key: MyProvider()`, an `LLMProvider` subclass) and the tools (`tools_factory`, returning a `ToolRegistry`). Hooks go in `Agent(hooks=[...])`, as in [Lifecycle hooks](lifecycle-hooks.md).

A custom sandbox must keep the isolation guarantees in [AGENTS.md section 5](../../AGENTS.md): no network by default, no API keys inside, resource limits, file operations inside the workspace.

## Test your app without a key

`agent_forge.testing` runs an `Agent` in your own tests with a scripted model and no key ([ADR-050](../adr/050-sdk-for-agentic-apps.md)).

```python
from agent_forge import Agent
from agent_forge.testing import FolderSandbox, ScriptedModel, call, init_repo, reply

def test_agent_fixes_add(tmp_path):
    repo = init_repo(tmp_path / "repo", {"calc.py": "def add(a, b):\n    return a - b\n"})
    model = ScriptedModel([
        call("write_file", path="calc.py", content="def add(a, b):\n    return a + b\n"),
        reply("Fixed add()."),
    ])
    agent = Agent(provider_factory=model.factory, sandbox_factory=FolderSandbox.factory,
                  api_key="unused")
    result = agent.run_sync("Fix add()", repo=repo,
                            verify_command="python3 -c 'from calc import add; assert add(2, 3) == 5'")
    assert result.verified
    assert model.tool_calls_made == ["write_file"]
```

| Helper | What it does |
| --- | --- |
| `ScriptedModel(script)` | Replays one entry per model call. `model.factory` goes in `provider_factory`. `requests`, `tools_offered` and `tool_calls_made` record what happened. |
| `reply(text)` | The model answers and calls no tool, which ends the run. |
| `call(tool, **args)`, `calls(*steps)` | The model calls one tool, or several in one turn. |
| A function `(messages) -> Step or LLMResponse` | Decide the next turn from what the agent sent, for example the last tool output. |
| `FolderSandbox.factory` | Runs commands on the host in the run's folder, with `/workspace` mapped onto it. **Not isolated: tests only.** |
| `init_repo(path, files)` | Creates a Git repository with those files committed. |

A run that asks for more steps than the script has fails with `ScriptExhaustedError`, and `result.error` says which step was missing.

## How to test it

```bash
pytest tests/unit/test_public_api.py -v
```

`test_standalone_script_runs_a_verified_run` writes a host script outside the repository that imports only `agent_forge` names, plugs in its own sandbox and model, and checks a verified patch. `test_public_api_matches_snapshot` fails when a public name or signature changes.

## Limits

- Only warnings and errors are logged, to stderr. Set `AGENT_FORGE_LOGGING_LEVEL` to change that.
- A missing key or sandbox raises before the run starts. Once it runs, a failure is in `result.state` and `result.error`.
- `FileSessionStore` moves journals; run summaries still go to `~/.agent-forge/runs`.
- Sessions from the SDK (`Agent.session`) have no verify step per turn; see [Streaming and sessions](sdk-streaming-and-sessions.md).

## Related

- [ADR-042](../adr/042-public-python-api.md) · [ADR-050](../adr/050-sdk-for-agentic-apps.md)
- [Verified coding runs](verified-coding-runs.md)
- [Live check, December 2026](../eval/python-sdk-2026-12.md)
