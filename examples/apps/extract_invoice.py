"""Extract a typed record from a document: an invoice into a Pydantic model.

Run it:
    python examples/apps/extract_invoice.py              # a real model
    python examples/apps/extract_invoice.py --scripted   # no key, for tests

What it shows: `output_type=` returns a validated object in `result.output`,
and `files=` gives a scratch run its input. Guide: docs/features/agentic-apps.md
"""

from __future__ import annotations

import argparse

from pydantic import BaseModel, Field

from agent_forge import Agent


class LineItem(BaseModel):
    description: str
    quantity: int = Field(ge=1)
    unit_price: float = Field(ge=0)


class Invoice(BaseModel):
    vendor: str
    invoice_number: str
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    items: list[LineItem]
    total: float


INVOICE = """\
ACME Office Supply                      Invoice no. 2026-0042
Bill to: Example Corp                   Date: 2026-12-01

  3 x Stapler ................ 12.50 EUR each
  10 x Notebook A5 ............ 2.20 EUR each

  Total due: 59.50 EUR
"""


def scripted_options() -> dict:
    from agent_forge.testing import FolderSandbox, ScriptedModel, call, reply

    model = ScriptedModel(
        [
            call("read_file", path="invoice.txt"),
            call(
                "submit_result",
                vendor="ACME Office Supply",
                invoice_number="2026-0042",
                currency="EUR",
                items=[
                    {"description": "Stapler", "quantity": 3, "unit_price": 12.5},
                    {"description": "Notebook A5", "quantity": 10, "unit_price": 2.2},
                ],
                total=59.5,
            ),
            reply("Extracted the invoice."),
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

    agent = Agent(
        provider=args.provider,
        model=args.model,
        max_cost_usd=0.05,
        **(scripted_options() if args.scripted else {}),
    )
    result = agent.run_sync(
        "Extract the invoice in invoice.txt.",
        files={"invoice.txt": INVOICE},
        output_type=Invoice,
    )
    invoice = result.output
    if invoice is None:
        raise SystemExit(f"no invoice: {result.state} {result.error}")
    computed = sum(i.quantity * i.unit_price for i in invoice.items)
    print(f"{invoice.vendor} #{invoice.invoice_number}: {len(invoice.items)} items")
    print(f"total {invoice.total:.2f} {invoice.currency} (items add up to {computed:.2f})")


if __name__ == "__main__":
    main()
