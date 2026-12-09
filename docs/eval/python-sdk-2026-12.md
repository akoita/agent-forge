# Python SDK live check, December 2026

**Result:** a seven-line host script using only `from agent_forge import Agent` fixed a failing test with Claude Haiku 5.5, and the fix passed `pytest -q` on a clean checkout. This is the evidence for issue [#287](https://github.com/akoita/agent-forge/issues/287).

```python
from agent_forge import Agent

agent = Agent(provider="anthropic", model="claude-haiku-5-5", max_iterations=10, max_cost_usd=0.1)
result = agent.run_sync("Make the failing test pass.", repo="/tmp/live-sdk/repo", verify_command="pytest -q")
print(result.state, result.verified, result.iterations, result.total_tokens)
print(result.patch)
```

| Field | Value |
| --- | --- |
| `state`, `verified` | `completed`, `True` |
| `iterations`, `total_tokens` | 3, 16,753 |
| `patch` | `calc.py`: `return a - b` → `return a + b` |

The repository was a two-file Python package with a failing `test_add`. The sandbox was the default Docker backend. The caller's checkout stayed unchanged; the patch came back in `result.patch`.
