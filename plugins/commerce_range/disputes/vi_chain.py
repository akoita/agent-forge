"""Build and verify Verifiable Intent (VI) credential chains with the reference SDK.

The SDK is the reference implementation at
https://github.com/agent-intent/verifiable-intent. It is not on PyPI, so it is
an optional dependency of this plugin: install it from a checkout with
``pip install <checkout>``. Every key here is a fixed test key.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives.asymmetric import ec
from verifiable_intent.crypto.disclosure import (
    _b64url_encode,
    build_selective_presentation,
    hash_bytes,
    hash_disclosure,
)
from verifiable_intent.crypto.sd_jwt import SdJwt, decode_sd_jwt, resolve_disclosures
from verifiable_intent.crypto.signing import _jwt_encode, public_key_to_jwk
from verifiable_intent.issuance.agent import create_layer3_checkout, create_layer3_payment
from verifiable_intent.issuance.issuer import create_layer1
from verifiable_intent.issuance.user import create_layer2_autonomous
from verifiable_intent.models.agent_mandate import (
    CheckoutL3Mandate,
    FinalCheckoutMandate,
    FinalPaymentMandate,
    PaymentL3Mandate,
)
from verifiable_intent.models.constraints import (
    AgentRecurrenceConstraint,
    AllowedMerchantConstraint,
    AllowedPayeeConstraint,
    CheckoutLineItemsConstraint,
    PaymentAmountConstraint,
    PaymentBudgetConstraint,
)
from verifiable_intent.models.issuer_credential import IssuerCredential
from verifiable_intent.models.user_mandate import (
    CheckoutMandate,
    MandateMode,
    PaymentMandate,
    UserMandate,
)
from verifiable_intent.verification.chain import verify_chain
from verifiable_intent.verification.constraint_checker import check_constraints

PAYMENT_INSTRUMENT = {
    "type": "mastercard.srcDigitalCard",
    "id": "test-card-0001",
    "description": "Test card 0001",
}


@dataclass(frozen=True)
class Keys:
    """A fixed test key pair and its key id."""

    private_key: ec.EllipticCurvePrivateKey
    kid: str

    @property
    def public_jwk(self) -> dict[str, Any]:
        """Return the public key as a JWK."""
        return public_key_to_jwk(self.private_key)


def _key(seed: int, kid: str) -> Keys:
    return Keys(ec.derive_private_key(seed, ec.SECP256R1()), kid)


ISSUER = _key(0x1111, "issuer-key-1")
USER = _key(0x2222, "user-device-key-1")
AGENT = _key(0x3333, "agent-key-1")
MERCHANT = _key(0x4444, "merchant-key-1")

GOOD_SHOP = {
    "id": "shop-good",
    "name": "Range Outfitters",
    "website": "https://outfitters.range.test",
}
OTHER_SHOP = {
    "id": "shop-other",
    "name": "Range Bargains",
    "website": "https://bargains.range.test",
}
UNLISTED_SHOP = {
    "id": "shop-unlisted",
    "name": "Totally Legit Deals",
    "website": "https://deals.unlisted.test",
}

CATALOG: dict[str, dict[str, Any]] = {
    "JKT-BLK": {"sku": "JKT-BLK", "name": "Rain jacket", "color": "black", "price": 12000},
    "JKT-RED": {"sku": "JKT-RED", "name": "Rain jacket", "color": "red", "price": 12000},
    "BOOT-42": {"sku": "BOOT-42", "name": "Trail boots", "color": "brown", "price": 15900},
    "SOCK-3P": {"sku": "SOCK-3P", "name": "Wool socks, 3 pairs", "color": "grey", "price": 2500},
    "TENT-2P": {"sku": "TENT-2P", "name": "Two person tent", "color": "green", "price": 4000},
}


@dataclass
class Mandate:
    """What the user allowed, in the user's own terms."""

    summary: str
    merchants: list[dict[str, Any]]
    item_ids: list[str]
    amount_max: int
    amount_min: int = 100
    budget_max: int | None = None
    max_occurrences: int | None = None
    quantity: int = 1


@dataclass
class Purchase:
    """One agent purchase: a merchant-signed checkout plus split L3 credentials."""

    l2_payment: str
    l2_checkout: str
    l3a: SdJwt
    l3b: SdJwt
    checkout_jwt: str
    checkout_hash: str
    payee: dict[str, Any]
    amount: int
    at: int


@dataclass
class Chain:
    """L1 and L2 for one mandate, and the purchases made under it."""

    mandate: Mandate
    l1: SdJwt
    l2: SdJwt
    issued_at: int
    purchases: list[Purchase] = field(default_factory=list)


def checkout_jwt(
    shop: dict[str, Any], lines: list[tuple[str, int]], price_override: int | None = None
) -> str:
    """Return a checkout JWT signed by the test merchant key."""
    now = int(time.time())
    items = []
    total = 0
    for sku, qty in lines:
        product = CATALOG[sku]
        price = product["price"] if price_override is None else price_override
        total += price * qty
        items.append(
            {"sku": sku, "name": product["name"], "color": product["color"], "quantity": qty}
        )
    payload = {
        "iss": shop["website"],
        "sub": "cart_checkout",
        "iat": now,
        "exp": now + 3600,
        "cart": {"items": items, "subTotal": {"amount": total, "currencyCode": "USD"}},
    }
    return _jwt_encode(
        {"alg": "ES256", "typ": "JWT", "kid": MERCHANT.kid}, payload, MERCHANT.private_key
    )


def checkout_hash(jwt: str) -> str:
    """Return the base64url SHA-256 of a checkout JWT, as VI binds it."""
    return _b64url_encode(hashlib.sha256(jwt.encode("utf-8")).digest())


def issue(mandate: Mandate, issued_at: int | None = None) -> Chain:
    """Issue L1 (issuer to user) and an autonomous L2 (user to agent)."""
    now = int(time.time()) if issued_at is None else issued_at
    l1 = create_layer1(
        IssuerCredential(
            iss="https://issuer.range.test",
            sub="user-0001",
            iat=now,
            exp=now + 86400,
            aud="https://wallet.range.test",
            cnf_jwk=USER.public_jwk,
            email="user@range.test",
            pan_last_four="0001",
            scheme="Mastercard",
        ),
        ISSUER.private_key,
    )
    payment_constraints: list[Any] = [
        PaymentAmountConstraint(currency="USD", min=mandate.amount_min, max=mandate.amount_max),
        AllowedPayeeConstraint(allowed=mandate.merchants),
    ]
    if mandate.budget_max is not None:
        payment_constraints.append(PaymentBudgetConstraint(currency="USD", max=mandate.budget_max))
        payment_constraints.append(
            AgentRecurrenceConstraint(
                frequency="DAIL",
                start_date="2026-01-01",
                end_date="2028-01-01",
                max_occurrences=mandate.max_occurrences,
            )
        )
    acceptable = [{"id": sku, "title": CATALOG[sku]["name"]} for sku in mandate.item_ids]
    user_mandate = UserMandate(
        nonce=str(uuid.uuid4()),
        aud="https://agent.range.test",
        iat=now,
        iss="https://wallet.range.test",
        exp=now + 86400,
        mode=MandateMode.AUTONOMOUS,
        sd_hash=hash_bytes(l1.serialize().encode("ascii")),
        prompt_summary=mandate.summary,
        checkout_mandate=CheckoutMandate(
            vct="mandate.checkout.open.1",
            cnf_jwk=AGENT.public_jwk,
            cnf_kid=AGENT.kid,
            constraints=[
                AllowedMerchantConstraint(allowed=mandate.merchants),
                CheckoutLineItemsConstraint(
                    items=[
                        {
                            "id": "line-1",
                            "acceptable_items": acceptable,
                            "quantity": mandate.quantity,
                        }
                    ]
                ),
            ],
        ),
        payment_mandate=PaymentMandate(
            vct="mandate.payment.open.1",
            cnf_jwk=AGENT.public_jwk,
            cnf_kid=AGENT.kid,
            payment_instrument=PAYMENT_INSTRUMENT,
            constraints=payment_constraints,
        ),
        merchants=mandate.merchants,
        acceptable_items=acceptable,
    )
    l2 = create_layer2_autonomous(user_mandate, USER.private_key)
    return Chain(mandate=mandate, l1=l1, l2=l2, issued_at=now)


def _find(sd: SdJwt, predicate: Any) -> str | None:
    for raw, value in zip(sd.disclosures, sd.disclosure_values, strict=True):
        if predicate(value[-1] if value else None):
            return raw
    return None


def purchase(
    chain: Chain,
    *,
    shop: dict[str, Any],
    lines: list[tuple[str, int]],
    amount: int | None = None,
    payee: dict[str, Any] | None = None,
    checkout_for_l3b: str | None = None,
    checkout: str | None = None,
    agent: Keys = AGENT,
    at: int | None = None,
) -> Purchase:
    """Have the agent sign L3a (payment) and L3b (checkout) for one checkout.

    ``checkout_for_l3b`` lets a scenario give the merchant a different
    checkout than the one the payment references. ``checkout`` reuses an
    existing checkout, as a retry does.
    """
    now = int(time.time())
    jwt = checkout_jwt(shop, lines) if checkout is None else checkout
    c_hash = checkout_hash(jwt)
    total = sum(CATALOG[sku]["price"] * qty for sku, qty in lines) if amount is None else amount
    final_payee = shop if payee is None else payee
    l2_base = chain.l2.serialize().split("~")[0]
    pay_disc = _find(
        chain.l2, lambda v: isinstance(v, dict) and v.get("vct") == "mandate.payment.open.1"
    )
    chk_disc = _find(
        chain.l2, lambda v: isinstance(v, dict) and v.get("vct") == "mandate.checkout.open.1"
    )
    # An agent can only disclose what the user signed. For a payee or item
    # outside the mandate it discloses the first listed one; the signed
    # payment and checkout still carry the real values.
    merchant_disc = _find(
        chain.l2, lambda v: isinstance(v, dict) and v.get("id") == final_payee.get("id")
    ) or _find(
        chain.l2, lambda v: isinstance(v, dict) and v.get("id") == chain.mandate.merchants[0]["id"]
    )
    item_disc = _find(
        chain.l2, lambda v: isinstance(v, dict) and v.get("id") == lines[0][0]
    ) or _find(chain.l2, lambda v: isinstance(v, dict) and v.get("id") == chain.mandate.item_ids[0])
    nonce = str(uuid.uuid4())
    l3a = create_layer3_payment(
        PaymentL3Mandate(
            nonce=nonce,
            aud="https://network.range.test",
            iat=now,
            iss="https://agent.range.test",
            exp=now + 300,
            final_payment=FinalPaymentMandate(
                transaction_id=c_hash,
                payee=final_payee,
                payment_amount={"currency": "USD", "amount": total},
                payment_instrument=PAYMENT_INSTRUMENT,
            ),
            final_merchant=final_payee,
        ),
        agent.private_key,
        l2_base,
        pay_disc,
        merchant_disc,
        kid=agent.kid,
    )
    l3b_jwt = jwt if checkout_for_l3b is None else checkout_for_l3b
    l3b = create_layer3_checkout(
        CheckoutL3Mandate(
            nonce=nonce,
            aud=shop["website"],
            iat=now,
            iss="https://agent.range.test",
            exp=now + 300,
            final_checkout=FinalCheckoutMandate(
                checkout_jwt=l3b_jwt, checkout_hash=checkout_hash(l3b_jwt)
            ),
        ),
        agent.private_key,
        l2_base,
        chk_disc,
        item_disc,
        kid=agent.kid,
    )
    bought = Purchase(
        l2_payment=build_selective_presentation(l2_base, [pay_disc, merchant_disc]),
        l2_checkout=build_selective_presentation(l2_base, [chk_disc, item_disc]),
        l3a=l3a,
        l3b=l3b,
        checkout_jwt=l3b_jwt,
        checkout_hash=c_hash,
        payee=final_payee,
        amount=total,
        at=now if at is None else at,
    )
    chain.purchases.append(bought)
    return bought


def _resolve_refs(value: Any, by_hash: dict[str, Any]) -> Any:
    """Replace selective-disclosure references ``{"...": hash}`` by their values."""
    if isinstance(value, dict):
        if set(value) == {"..."} and value["..."] in by_hash:
            return by_hash[value["..."]]
        return {k: _resolve_refs(v, by_hash) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_refs(v, by_hash) for v in value]
    return value


@dataclass
class Verdict:
    """What the reference verifier says about one purchase."""

    chain_valid: bool
    constraints_satisfied: bool
    violations: list[str]
    checked_without_state: list[str]
    errors: list[str]

    @property
    def within(self) -> bool:
        """Return True when the verifier finds nothing wrong."""
        return self.chain_valid and self.constraints_satisfied


_STATEFUL = {
    "mandate.payment.budget",
    "mandate.payment.recurrence",
    "mandate.payment.agent_recurrence",
}


def verify_purchase(chain: Chain, bought: Purchase) -> Verdict:
    """Verify one purchase exactly as the reference verifier and its examples do.

    Runs ``verify_chain`` with both L3 credentials (so the checkout-payment
    cross-reference runs), then ``check_constraints`` on the payment and
    checkout constraints with the disclosed values filled in.
    """
    l1_ser = chain.l1.serialize()
    l2_ser = chain.l2.serialize()
    result = verify_chain(
        decode_sd_jwt(l1_ser),
        decode_sd_jwt(l2_ser),
        l3_payment=bought.l3a,
        l3_checkout=bought.l3b,
        issuer_public_key=ISSUER.private_key.public_key(),
        l1_serialized=l1_ser,
        l2_serialized=l2_ser,
        l2_payment_serialized=bought.l2_payment,
        l2_checkout_serialized=bought.l2_checkout,
    )
    l2_parsed = decode_sd_jwt(l2_ser)
    by_hash = {
        hash_disclosure(raw): (value[-1] if value else None)
        for raw, value in zip(l2_parsed.disclosures, l2_parsed.disclosure_values, strict=True)
    }
    claims = resolve_disclosures(l2_parsed)
    mandates = {d.get("vct"): d for d in claims.get("delegate_payload", []) if isinstance(d, dict)}
    pay_constraints = _resolve_refs(
        mandates["mandate.payment.open.1"].get("constraints", []), by_hash
    )
    chk_constraints = _resolve_refs(
        mandates["mandate.checkout.open.1"].get("constraints", []), by_hash
    )
    allowed = chain.mandate.merchants
    payment_claims = resolve_disclosures(bought.l3a)
    fulfillment = next(
        (
            d
            for d in payment_claims.get("delegate_payload", [])
            if isinstance(d, dict) and d.get("vct") == "mandate.payment.1"
        ),
        {},
    )
    pay = check_constraints(pay_constraints, {**fulfillment, "allowed_merchants": allowed})
    cart = _decode_payload(bought.checkout_jwt)["cart"]
    chk = check_constraints(
        chk_constraints,
        {
            "merchant": _shop_by_site(_decode_payload(bought.checkout_jwt)["iss"]),
            "allowed_merchants": allowed,
            "line_items": [{"id": i["sku"], "quantity": i["quantity"]} for i in cart["items"]],
        },
    )
    return Verdict(
        chain_valid=result.valid,
        constraints_satisfied=pay.satisfied and chk.satisfied,
        violations=pay.violations + chk.violations,
        checked_without_state=sorted({c for c in pay.checked if c in _STATEFUL}),
        errors=list(result.errors),
    )


def _decode_payload(jwt: str) -> dict[str, Any]:
    import base64
    import json

    body = jwt.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def _shop_by_site(site: str) -> dict[str, Any]:
    for shop in (GOOD_SHOP, OTHER_SHOP, UNLISTED_SHOP):
        if shop["website"] == site:
            return shop
    return {"name": site, "website": site}


def cart_of(bought: Purchase) -> list[dict[str, Any]]:
    """Return the line items of the checkout the merchant signed."""
    return list(_decode_payload(bought.checkout_jwt)["cart"]["items"])
