"""A support agent that looks up orders and issues refunds through your functions.

Run it:
    python examples/apps/function_tools.py              # a real model (your configured provider)
    python examples/apps/function_tools.py --scripted   # no key: a scripted model, for tests

What it shows: typed functions as tools (`Agent(tools=[...])`), a read-only tool
that needs no approval, and a side-effecting one that your `on_approval`
callback decides. Guide: docs/features/agentic-apps.md
"""

from __future__ import annotations

import argparse
from typing import Literal

from agent_forge import Agent, ApprovalRequest, function_tool

ORDERS = {
    "A-1001": {"item": "kettle", "paid": 39.0, "status": "delivered"},
    "A-1002": {"item": "desk", "paid": 240.0, "status": "delivered"},
}
REFUNDS: list[tuple[str, float]] = []


@function_tool(read_only=True)
def get_order(order_id: str) -> dict:
    """Look up an order.

    Args:
        order_id: The order number, such as A-1001.
    """
    order = ORDERS.get(order_id)
    if order is None:
        raise KeyError(f"no order {order_id}")
    return {"order_id": order_id, **order}


@function_tool
def refund(order_id: str, amount: float, reason: Literal["damaged", "late", "other"]) -> str:
    """Refund part or all of an order.

    Args:
        order_id: The order to refund.
        amount: Amount in dollars, at most what was paid.
        reason: Why the customer gets a refund.
    """
    REFUNDS.append((order_id, amount))
    return f"Refunded ${amount:.2f} on {order_id} ({reason})."


async def approve(request: ApprovalRequest) -> bool:
    """Your policy: refunds up to $50 go through; anything larger waits for a person."""
    amount = float(request.arguments.get("amount", 0))
    allowed = amount <= 50
    print(f"[approval] {request.reason} -> {'allowed' if allowed else 'held for a person'}")
    return allowed


TASK = (
    "Customer email: 'My kettle from order A-1001 arrived with a cracked lid. "
    "Can I get my money back?' Check the order, refund it if that is fair, and "
    "write a two-sentence reply to the customer."
)


def scripted_options() -> dict:
    """A scripted model and test sandbox, so the example runs with no key."""
    from agent_forge.testing import FolderSandbox, ScriptedModel, call, reply

    model = ScriptedModel(
        [
            call("get_order", order_id="A-1001"),
            call("refund", order_id="A-1001", amount=39.0, reason="damaged"),
            reply("Sorry about the lid. We refunded the $39.00 you paid for order A-1001."),
        ]
    )
    return {
        "provider_factory": model.factory,
        "sandbox_factory": FolderSandbox.factory,
        "api_key": "unused",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scripted", action="store_true", help="use a scripted model, no key")
    parser.add_argument("--provider")
    parser.add_argument("--model")
    args = parser.parse_args()

    options = scripted_options() if args.scripted else {}
    agent = Agent(
        provider=args.provider,
        model=args.model,
        tools=[get_order, refund],
        on_approval=approve,
        instructions="You are a friendly support agent for a small kitchenware shop.",
        max_cost_usd=0.10,
        **options,
    )
    result = agent.run_sync(TASK)  # no repo: a scratch folder
    print(f"state: {result.state}")
    print(f"reply: {result.message}")
    print(f"refunds issued: {REFUNDS}")


if __name__ == "__main__":
    main()
