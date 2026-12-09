# Lifecycle hooks live check, December 2026

**Result:** a `stop` hook kept a live Claude Haiku 5.5 run working until it added the tests the hook asked for. The run cost $0.0011. This is the evidence for issue [#286](https://github.com/akoita/agent-forge/issues/286).

## Setup

User config (`~/.agent-forge/config.toml`):

```toml
[[hooks.stop]]
name = "needs-tests"
command = "test -f test_hello.py || { echo 'add a pytest file test_hello.py that tests hello.py' >&2; exit 2; }"

[[hooks.pre_tool]]
name = "no-rm"
matcher = "run_shell"
command = "python3 -c \"import json,sys; c=json.load(sys.stdin)['tool_input'].get('command',''); sys.exit(2 if 'rm ' in c else 0)\""
```

Task, in an empty repository: "Create hello.py with a function greet(name) that returns 'Hello, <name>!'." The task does not mention tests.

## What the run journaled

| Decision | Hook | Detail |
| --- | --- | --- |
| allow | `no-rm` (pre_tool) | Two shell calls before the model said it was done |
| block | `needs-tests` (stop) | "add a pytest file test_hello.py that tests hello.py" |
| allow | `no-rm` (pre_tool) | The model's next shell call, after the stop hook sent it back |

The run completed in 5 steps with 30,199 tokens and left `hello.py` and `test_hello.py`. The deny path of `pre_tool` hooks is covered by `tests/unit/test_hooks.py`.
