"""Starter ``system.yaml`` files and the JSON Schema for editors (#576)."""

from __future__ import annotations

import json
from typing import Any

from agent_forge_cloud.systems.schema import MultiAgentSystemSpec

__all__ = ["SCHEMA_URL", "TEMPLATES", "render_template", "system_json_schema"]

#: Where editors fetch the schema from; also committed at ``schemas/system.schema.json``.
SCHEMA_URL = "https://raw.githubusercontent.com/akoita/agent-forge/main/schemas/system.schema.json"

_HEADER = """\
# yaml-language-server: $schema={schema_url}
# An Agent Forge system. Check it:   agent-forge system validate {path}
# Simulate it (no model calls):      agent-forge system run {path} --goal "..." --repo .
# Run real agents on a scratch copy: agent-forge system run {path} --goal "..." --repo . --live
# Reference: https://github.com/akoita/agent-forge/blob/main/docs/system-spec.md
api_version: agent-forge.io/v1alpha1
kind: AgentSystem
metadata:
  name: {name}
  version: 0.1.0
  description: {description}
"""

_AGENT = """\
  - id: {id}
    role: worker
    description: {description}
    instructions: >-
      {instructions}
    model:
      provider: {provider}
      model: {model}
    # A live run leases only the keys an agent declares, from your environment.
    secrets:
      - name: {provider}
        env_var: {key_env}
    tools:
      builtin: [read_file, write_file, edit_file, run_shell]
    sandbox:
      backend: {backend}
      network_enabled: false
    approvals:
      mode: auto          # a live run has no one to ask; destructive steps follow this mode
    budget:
      max_iterations: 20
      max_tokens: 400000
      max_cost_usd: 0.50
{extra}"""

_FOOTER = """\
budgets:
  max_total_tokens: {total_tokens}
  max_total_cost_usd: {total_cost}
  max_concurrent_agents: {concurrency}
  max_wall_clock_seconds: 1800
eval_contract:
  verify_command: {verify}   # must pass on the merged result
  min_verified_rate: 1.0
"""


def _single(opts: dict[str, Any]) -> str:
    return (
        _HEADER.format(
            description=json.dumps("One agent that changes the project and checks it."), **opts
        )
        + "entry_agent: coder\nagents:\n"
        + _AGENT.format(
            id="coder",
            description=json.dumps("Makes the requested change"),
            instructions="Make the requested change, then run the tests before finishing.",
            extra=f"    verify_command: {opts['verify']}\n",
            **opts,
        )
        + _FOOTER.format(total_tokens=400_000, total_cost=0.5, concurrency=1, **opts)
    )


def _pipeline(opts: dict[str, Any]) -> str:
    return (
        _HEADER.format(
            description=json.dumps(
                "Implement the change, then document it: two agents in sequence."
            ),
            **opts,
        )
        + "entry_agent: implementer\nagents:\n"
        + _AGENT.format(
            id="implementer",
            description=json.dumps("Implements the requested change with tests"),
            instructions="Implement the requested change and add or update tests for it.",
            extra=f"    verify_command: {opts['verify']}\n",
            **opts,
        )
        + _AGENT.format(
            id="documenter",
            description=json.dumps("Documents the change once it is merged"),
            instructions=(
                "Update the README and any docs for the change the implementer made. "
                "Change documentation only."
            ),
            extra='    scope_globs: ["README*", "docs/**", "*.md"]\n',
            **opts,
        )
        + "edges:\n  - source: implementer\n    target: documenter\n    kind: handoff\n"
        + _FOOTER.format(total_tokens=800_000, total_cost=1.0, concurrency=1, **opts)
    )


def _parallel(opts: dict[str, Any]) -> str:
    return (
        _HEADER.format(
            description=json.dumps("Two agents work at once on separate parts of the project."),
            **opts,
        )
        + "entry_agent: backend\nagents:\n"
        + _AGENT.format(
            id="backend",
            description=json.dumps("Owns the server code"),
            instructions="Make the server-side part of the requested change.",
            extra='    scope_globs: ["src/server/**", "tests/server/**"]\n',
            **opts,
        )
        + _AGENT.format(
            id="frontend",
            description=json.dumps("Owns the client code"),
            instructions="Make the client-side part of the requested change.",
            extra='    scope_globs: ["src/client/**", "tests/client/**"]\n',
            **opts,
        )
        + "triggers:\n  - id: cli\n    kind: cli\n    entry_agent: backend\n"
        "  - id: cli-frontend\n    kind: cli\n    entry_agent: frontend\n"
        + _FOOTER.format(total_tokens=800_000, total_cost=1.0, concurrency=2, **opts)
    )


#: Template name -> (one-line description, renderer).
TEMPLATES: dict[str, tuple[str, Any]] = {
    "single": ("One agent that makes a change and checks it.", _single),
    "pipeline": ("An implementer, then a documenter, in sequence.", _pipeline),
    "parallel": ("Two agents on separate folders at the same time.", _parallel),
}


def render_template(
    template: str,
    *,
    name: str,
    path: str,
    provider: str,
    model: str,
    key_env: str,
    verify: str = "python3 -m pytest -q",
    backend: str = "bwrap",
) -> str:
    """Return the YAML text of *template* for these settings.

    Raises:
        KeyError: *template* is not one of :data:`TEMPLATES`.
    """
    _description, render = TEMPLATES[template]
    opts = {
        "name": name,
        "path": path,
        "provider": provider,
        "model": model,
        "key_env": key_env,
        "verify": json.dumps(verify),
        "backend": backend,
        "schema_url": SCHEMA_URL,
    }
    return str(render(opts))


def system_json_schema() -> dict[str, Any]:
    """The JSON Schema of ``system.yaml`` (draft 2020-12), from the Pydantic model."""
    schema = MultiAgentSystemSpec.model_json_schema()
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_URL,
        "title": "Agent Forge system (agent-forge.io/v1alpha1)",
        **{k: v for k, v in schema.items() if k != "title"},
    }
