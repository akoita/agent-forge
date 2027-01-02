# ADR-050: SDK Additions for Building Agentic Apps

- **Status:** Accepted
- **Date:** 2026-12-11
- **Issues:** [#569](https://github.com/akoita/agent-forge/issues/569) – [#574](https://github.com/akoita/agent-forge/issues/574) · Epic [#578](https://github.com/akoita/agent-forge/issues/578)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-042](042-public-python-api.md) (public API and seams), [ADR-046](046-result-files-and-gated-web-tools.md) (result files)

## Context

ADR-042 made `Agent` a stable way to run one verified coding task. Apps that use agents for other work need more: test without a key, give the agent their own functions, get a typed answer, run without a repository, show progress, and keep a conversation. Without these, app code reaches into internal modules, which ADR-042 exists to prevent.

## Decision

1. **`agent_forge.testing` is public.** It holds `ScriptedModel` (replays `reply`, `call` and callable steps), `FolderSandbox` (a host-folder stand-in, documented as not isolated and test-only) and `init_repo`. Its names are covered by the public API snapshot.
2. **Function tools run in the host process.** `@function_tool` builds a `Tool` from a typed function; the schema comes from type hints and the docstring. The function is the app's own code, not model-written code, so it runs beside the agent, not in the sandbox. It is side-effecting and goes through the approval gate unless declared `read_only=True`. Model-written commands still run only in the sandbox.
3. **Structured results use a final tool.** `output_type` (any type Pydantic validates: a model, a dataclass, `list[str]`) adds a `submit_result` tool with that schema. Validation errors go back to the model, and a valid call fills `RunResult.output`. A completion clause fails the run that ends without one, after two reminders. A tool works with every provider, unlike each vendor's native structured-output mode.
4. **`repo=None` means a scratch folder.** The run gets a fresh temporary folder, seeded from `files=`, removed afterwards unless kept. App `instructions` are added to the system prompt; they do not replace the safety rules in it.
5. **Streaming is a view over the event bus.** `Agent.stream` subscribes to the run's `EventBus` and yields small frozen event dataclasses ending in `RunFinished`. No second event path exists.
6. **Sessions wrap `DevSession`.** `Agent.session()` exposes the same multi-turn state the CLI chat and Studio use, with the same seams as `Agent.run`.
7. **One agent calls another as a tool (added 2027-01-02).** `Agent.as_tool` wraps an agent; the calling agent keeps control, as in the "agents as tools" pattern other frameworks share. The called agent works on a copy, and a check decides its result. A run started inside another run's tool call counts for the caller: tokens, cost, limits, the outside-text mark and refusals. Its approvals are at least as strict as the caller's. Handing a whole conversation over to another agent is left out: nobody would own the final check.

## Consequences

- **Positive:** An app can be built, tested and run with public imports only, and every example runs in CI without keys.
- **Accepted costs:** More public names to keep stable. Function tools widen what an agent can do on the host, so their approval default is strict and the docs state the boundary.
- **Revisit when:** a provider-neutral native structured-output mode becomes reliable across our supported models, or apps need function tools to run inside the sandbox.
