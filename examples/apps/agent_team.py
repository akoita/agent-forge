"""A support lead that calls two specialist agents to answer a customer.

Run it:
    python examples/apps/agent_team.py              # a real model (your configured provider)
    python examples/apps/agent_team.py --scripted   # no key: scripted models, for tests

What it shows: agents that call each other (`Agent.as_tool`). The lead asks one
agent to fix the reported bug, which only counts when the project's own check
passes, and another to read the refund policy and return a typed decision. The
program gets the checked patch. Guide: docs/features/agent-teams.md
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from agent_forge import Agent, RunResult
from agent_forge.testing import init_repo

SHOP = {
    "cart.py": (
        "def total(prices, discount=0.0):\n"
        '    """Sum of the prices, with the discount (0.1 is 10%) taken off once."""\n'
        "    amount = sum(p * (1 - discount) for p in prices)\n"
        "    return round(amount * (1 - discount), 2)\n"
    ),
    "test_cart.py": (
        "import unittest\n\nfrom cart import total\n\n\n"
        "class TestCart(unittest.TestCase):\n"
        "    def test_discount_is_taken_once(self):\n"
        "        self.assertEqual(total([50, 50], 0.1), 90.0)\n\n"
        "    def test_no_discount(self):\n"
        "        self.assertEqual(total([20, 5]), 25)\n"
    ),
}
POLICY = """# Refunds
- We charged too much: refund the difference.
- We charged too little by mistake: the customer keeps the lower price.
- Changed their mind: refund within 30 days, unused items only.
"""
EMAIL = (
    "Hi, my basket was $100 and I used SAVE10. The receipt says $81, not $90. "
    "Will you charge me the rest? It looks like the discount was applied twice."
)


class Decision(BaseModel):
    """What the policy says about the customer's case."""

    action: Literal["refund", "no_charge", "ask_a_person"]
    reason: str


def scripted(*steps: object) -> dict:
    """A scripted model and test sandbox, so the example runs with no key."""
    from agent_forge.testing import FolderSandbox, ScriptedModel

    return {
        "provider_factory": ScriptedModel(steps).factory,  # type: ignore[arg-type]
        "sandbox_factory": FolderSandbox.factory,
        "api_key": "unused",
    }


def scripts() -> tuple[dict, dict, dict]:
    """The steps each agent's model would take."""
    from agent_forge.testing import call, calls, reply

    fixer = scripted(
        call("read_file", path="cart.py"),
        call(
            "edit_file",
            path="cart.py",
            old_text="sum(p * (1 - discount) for p in prices)",
            new_text="sum(prices)",
        ),
        reply("total() took the discount off each price and then again off the sum."),
    )
    policy = scripted(
        call("read_file", path="policy.md"),
        call("submit_result", action="no_charge", reason="We charged too little by mistake."),
        reply("Done."),
    )
    lead = scripted(
        calls(
            call("fix_bug", task="A 10% discount on a $100 basket gives $81 instead of $90."),
            call("check_policy", task="We charged $81 instead of $90. Does the customer owe $9?"),
        ),
        reply("Thanks for telling us. You keep the $81 price, and the discount bug is fixed."),
    )
    return lead, fixer, policy


def answer(email: str, repo: Path, *, use_scripts: bool, **model: str | None) -> RunResult:
    """Have the team handle *email*; return the lead's run."""
    lead_options, fixer_options, policy_options = scripts() if use_scripts else ({}, {}, {})

    fix_bug = Agent(
        instructions="You fix bugs in our shop's code with the smallest change that works.",
        **model,
        **fixer_options,
    ).as_tool(
        "fix_bug",
        "Find and fix a bug in the shop's code. Describe what is wrong and what is expected.",
        repo=repo,
        verify_command="python3 -m unittest",  # your project's own check
        protected_paths=["test_cart.py"],  # the fixer may not change what judges it
    )
    check_policy = Agent(
        instructions="Answer from policy.md only.", **model, **policy_options
    ).as_tool(
        "check_policy",
        "Decide what our refund policy says about a customer's case.",
        files={"policy.md": POLICY},
        output_type=Decision,
    )
    lead = Agent(
        instructions=(
            "You lead a small shop's support team. Use fix_bug for faults in the shop's code "
            "and check_policy for money questions. Say a bug is fixed only when check_passed "
            "is true. Then write a two-sentence reply to the customer."
        ),
        tools=[fix_bug, check_policy],
        max_cost_usd=0.20,  # for the whole team
        **model,
        **lead_options,
    )
    return lead.run_sync(f"Customer email:\n{email}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scripted", action="store_true", help="use scripted models, no key")
    parser.add_argument("--provider")
    parser.add_argument("--model")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as folder:
        repo = init_repo(Path(folder) / "shop", SHOP)
        result = answer(
            EMAIL, repo, use_scripts=args.scripted, provider=args.provider, model=args.model
        )
    for part in result.delegated:
        print(f"[{part.tool}] {part.result}")
        if part.result.output is not None:
            print(f"  decision: {part.result.output}")
        if part.result.patch:
            print(part.result.patch)
    print(f"reply: {result.message}")
    print(f"whole team: {result.total_tokens:,} tokens, ${result.cost_usd:.4f}")


if __name__ == "__main__":
    main()
