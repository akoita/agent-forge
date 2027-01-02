"""Pause at a refund, let the program end, and continue when a person has answered.

Run it:
    python examples/apps/approve_later.py start                  # a real model
    python examples/apps/approve_later.py answer RUN_ID DIGEST yes
    python examples/apps/approve_later.py --scripted             # no key: both steps, for tests

What it shows: `Agent(wait_for_approval=True)`, `result.waiting_approval` and
`Agent.resume()` with an answer for exactly the action that was shown.
Guide: docs/features/waiting-approvals.md
"""

from __future__ import annotations

import argparse
import getpass
import subprocess
import sys

from agent_forge import Agent, ApprovalAnswer, RunResult, function_tool

TASK = "Order A-1002 arrived broken. Refund the $240 the customer paid, then confirm in a sentence."


@function_tool
def refund(order_id: str, amount: float) -> str:
    """Refund an order.

    Args:
        order_id: The order to refund.
        amount: Amount in dollars.
    """
    print(f"refund issued: {order_id} ${amount:.2f}")
    return f"Refunded ${amount:.2f} on {order_id}."


def build_agent(args: argparse.Namespace) -> Agent:
    """The same agent in both programs: same model, same tools."""
    options = {}
    if args.scripted:
        from agent_forge.testing import FolderSandbox, ScriptedModel, call, reply

        ask = call("refund", order_id="A-1002", amount=240.0)
        script = [ask] if args.step == "start" else [reply("We refunded the $240.00.")]
        options = {
            "provider_factory": ScriptedModel(script).factory,
            "sandbox_factory": FolderSandbox.factory,
            "api_key": "unused",
        }
    return Agent(
        provider=args.provider,
        model=args.model,
        tools=[refund],
        wait_for_approval=True,
        max_cost_usd=0.10,
        **options,
    )


def show(result: RunResult) -> None:
    print(f"state: {result.state}")
    waiting = result.waiting_approval
    if waiting is None:
        print(f"reply: {result.message}")
        return
    print(waiting.describe())
    print(f"To answer: answer {waiting.run_id} {waiting.digest} yes|no")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", nargs="?", choices=["start", "answer"])
    parser.add_argument("run_id", nargs="?")
    parser.add_argument("digest", nargs="?")
    parser.add_argument("decision", nargs="?", choices=["yes", "no"])
    parser.add_argument("--scripted", action="store_true", help="use a scripted model, no key")
    parser.add_argument("--provider")
    parser.add_argument("--model")
    args = parser.parse_args()
    if args.step == "answer" and not (args.run_id and args.digest and args.decision):
        parser.error("answer needs RUN_ID DIGEST yes|no")
    if args.step is None and not args.scripted:
        parser.error("choose start or answer")

    both = args.step is None
    if both:
        args.step = "start"
    agent = build_agent(args)
    if args.step == "answer":
        # In a web app, answered_by is the signed-in person, checked by your app.
        answer = ApprovalAnswer(args.decision == "yes", args.digest, getpass.getuser())
        show(agent.resume_sync(args.run_id, answer))
        return
    result = agent.run_sync(TASK)
    show(result)
    if both and result.waiting_approval is not None:
        print("--- a second program, later ---", flush=True)
        ids = [result.run_id, result.waiting_approval.digest]
        command = [sys.executable, __file__, "answer", *ids, "yes", "--scripted"]
        subprocess.run(command, check=True)


if __name__ == "__main__":
    main()
