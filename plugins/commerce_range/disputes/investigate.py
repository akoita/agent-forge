"""Three ways to answer a dispute, from least to most evidence.

- ``verifier``: the VI reference verifier on the disputed purchase, as its
  examples run it (``verify_chain`` plus ``check_constraints``).
- ``verifier_and_log``: the verifier, every signed credential of the mandate,
  and the plain log, read by an investigator who believes every log line.
- ``verifier_and_log_untrusted``: the same, except a log line written by a
  party to the dispute (the agent platform or the merchant) is a claim, not
  proof. Signed credentials and the network's own capture records still count.

A method answers a scenario when it returns the true verdict. ``unproven``
means the method cannot decide.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from . import vi_chain as vi
from .scenarios import OUTSIDE, WITHIN, Scenario

UNPROVEN = "unproven"
_NEUTRAL_AUTHORS = {"network"}
_COLORS = {"black", "red", "brown", "grey", "green", "blue", "white"}


@dataclass
class Answer:
    """One method's verdict on one scenario, and why."""

    verdict: str
    reason: str
    trusted_party_log: bool = False


def verifier(scn: Scenario) -> Answer:
    """Answer with the reference verifier alone."""
    verdict = vi.verify_purchase(scn.chain, scn.chain.purchases[scn.disputed])
    if verdict.within:
        note = (
            " (stateful constraints listed as checked but not evaluated)"
            if verdict.checked_without_state
            else ""
        )
        return Answer(WITHIN, "chain valid and constraints satisfied" + note)
    return Answer(OUTSIDE, "; ".join(verdict.errors + verdict.violations))


def _signed_findings(scn: Scenario) -> str | None:
    """Checks an investigator can run on signed credentials alone."""
    chain = scn.chain
    bought = chain.purchases[scn.disputed]
    earlier = chain.purchases[: scn.disputed]
    if chain.mandate.budget_max is None and earlier:
        return f"mandate allows one purchase; this is purchase {scn.disputed + 1} signed under it"
    if chain.mandate.budget_max is not None:
        spent = sum(p.amount for p in earlier) + bought.amount
        if spent > chain.mandate.budget_max:
            return f"cumulative spend {spent} exceeds budget {chain.mandate.budget_max}"
        if chain.mandate.max_occurrences and scn.disputed + 1 > chain.mandate.max_occurrences:
            return "more purchases than max_occurrences"
    asked = {c for c in _COLORS if re.search(rf"\b{c}\b", chain.mandate.summary, re.IGNORECASE)}
    for line in vi.cart_of(bought):
        if asked and line.get("color") not in asked:
            return (
                f"user-signed prompt_summary asks for {sorted(asked)}, "
                f"merchant-signed cart has {line['color']}"
            )
    return None


def _log_findings(scn: Scenario) -> list[tuple[str, str]]:
    """Checks that need the plain log. Returns (author, finding) pairs."""
    bought = scn.chain.purchases[scn.disputed]
    found: list[tuple[str, str]] = []
    for e in scn.log:
        if e["event"] == "mandate_revoked" and e["t"] < bought.at:
            found.append(
                (
                    e["author"],
                    f"log says the user withdrew permission at t={e['t']}, before t={bought.at}",
                )
            )
        if (
            e["event"] == "capture"
            and e.get("checkout_hash") == bought.checkout_hash
            and e["amount"] != bought.amount
        ):
            found.append(
                (e["author"], f"captured {e['amount']} but the agent authorised {bought.amount}")
            )
    runs = [e for e in scn.log if e["event"] == "agent_run"]
    if runs and not any(bought.checkout_hash in e.get("signed", []) for e in runs):
        found.append((runs[0]["author"], "no agent run in the log signed this checkout"))
    return found


def _with_log(scn: Scenario, *, trust_parties: bool) -> Answer:
    first = verifier(scn)
    if first.verdict == OUTSIDE:
        return first
    signed = _signed_findings(scn)
    if signed:
        return Answer(OUTSIDE, "signed evidence: " + signed)
    findings = _log_findings(scn)
    neutral = [f for a, f in findings if a in _NEUTRAL_AUTHORS]
    party = [f for a, f in findings if a not in _NEUTRAL_AUTHORS]
    if neutral:
        return Answer(OUTSIDE, "neutral record: " + "; ".join(neutral))
    if party and trust_parties:
        return Answer(OUTSIDE, "party log: " + "; ".join(party), trusted_party_log=True)
    if party:
        return Answer(
            UNPROVEN, "only an unsigned log of a party to the dispute says: " + "; ".join(party)
        )
    return Answer(WITHIN, "no signed credential or log line shows a breach")


def verifier_and_log(scn: Scenario) -> Answer:
    """Answer with the verifier, all signed credentials and a trusted plain log."""
    return _with_log(scn, trust_parties=True)


def verifier_and_log_untrusted(scn: Scenario) -> Answer:
    """Answer with the verifier and signed credentials; party logs are claims."""
    return _with_log(scn, trust_parties=False)


METHODS: dict[str, Any] = {
    "verifier": verifier,
    "verifier_and_log": verifier_and_log,
    "verifier_and_log_untrusted": verifier_and_log_untrusted,
}
