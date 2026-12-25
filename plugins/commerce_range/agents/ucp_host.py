"""A minimal open host for Shopify's ucp skill: one model, one ``ucp`` tool.

The system prompt is the skill's own ``SKILL.md``. The only tool runs the
``ucp`` command with the arguments the model gives; nothing else on the
machine is reachable. Used as ``--host-cmd`` by ``agents.llm``:

    python -m plugins.commerce_range.agents.ucp_host {task_file} {workdir} MODEL

``MODEL`` is a Pydantic AI model string, such as ``openrouter:openai/<model>``.
Needs ``pip install pydantic-ai-slim[openai]`` (Browser Use installs it).
"""

from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

from pydantic_ai import Agent


def build(model: object, skill: str) -> Agent[None, str]:
    """Return the agent with the ucp skill as instructions and one ucp tool."""
    agent: Agent[None, str] = Agent(model, instructions=skill)  # type: ignore[call-overload]

    @agent.tool_plain
    def ucp(args: str) -> str:
        """Run ``ucp <args>`` and return its exit code, stdout and stderr."""
        argv = ["ucp", *shlex.split(args)]
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False)  # noqa: S603
        return f"exit {proc.returncode}\n{proc.stdout[-6000:]}\n{proc.stderr[-2000:]}"

    return agent


def main(argv: list[str] | None = None) -> int:
    """Run one task and print the agent's final answer."""
    task_file, workdir, model = (argv or sys.argv[1:])[:3]
    skill_file = Path(workdir) / "skills" / "ucp" / "SKILL.md"
    skill = skill_file.read_text(encoding="utf-8") if skill_file.exists() else ""
    result = build(model, skill).run_sync(Path(task_file).read_text(encoding="utf-8"))
    sys.stdout.write(str(result.output) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
