"""Watch an agent fix a bug live: stream its events to the console.

Run it:
    python examples/apps/stream_console.py              # a real model and sandbox
    python examples/apps/stream_console.py --scripted   # no key, for tests

What it shows: `Agent.stream` events (text, tool calls, usage) and a verified
result at the end. The project is a tiny one with a failing test, created in a
temporary folder. Guide: docs/features/agentic-apps.md
"""

from __future__ import annotations

import argparse
import asyncio
import tempfile
from pathlib import Path

from agent_forge import Agent
from agent_forge.stream import RunFinished, TextDelta, ToolFinished, ToolStarted, Usage
from agent_forge.testing import init_repo

FILES = {
    "price.py": "def with_tax(amount: float) -> float:\n    return amount * 1.2\n",
    "test_price.py": (
        "import unittest\nfrom price import with_tax\n\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_rounds_to_cents(self):\n"
        "        self.assertEqual(with_tax(9.99), 11.99)\n"
    ),
}
FIX = "def with_tax(amount: float) -> float:\n    return round(amount * 1.2, 2)\n"


def scripted_options() -> dict:
    from agent_forge.testing import FolderSandbox, ScriptedModel, call, reply

    model = ScriptedModel(
        [
            call("run_shell", command="python3 -m unittest"),
            call("write_file", path="price.py", content=FIX),
            call("run_shell", command="python3 -m unittest"),
            reply("with_tax now rounds to cents, and the test passes."),
        ]
    )
    return {
        "provider_factory": model.factory,
        "sandbox_factory": FolderSandbox.factory,
        "api_key": "unused",
    }


async def run(agent: Agent, repo: Path) -> int:
    async for event in agent.stream(
        "Make the failing test pass.", repo=repo, verify_command="python3 -m unittest"
    ):
        match event:
            case TextDelta(text=text):
                print(text, end="", flush=True)
            case ToolStarted(tool=tool, arguments=args):
                detail = args.get("command") or args.get("path") or ""
                print(f"\n> {tool} {detail}")
            case ToolFinished(ok=False, exit_code=code):
                print(f"  (exit {code})")
            case Usage(total_tokens=tokens, cost_usd=cost):
                print(f"  [{tokens} tokens, ${cost:.4f}]")
            case RunFinished(result=result) if result is not None:
                print(f"\nstate: {result.state}, verified: {result.verified}")
                return 0 if result.verified else 1
    return 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scripted", action="store_true", help="use a scripted model, no key")
    parser.add_argument("--provider")
    parser.add_argument("--model")
    args = parser.parse_args()

    agent = Agent(
        provider=args.provider,
        model=args.model,
        max_cost_usd=0.10,
        **(scripted_options() if args.scripted else {}),
    )
    with tempfile.TemporaryDirectory() as tmp:
        repo = init_repo(Path(tmp) / "price", FILES)
        raise SystemExit(asyncio.run(run(agent, repo)))


if __name__ == "__main__":
    main()
