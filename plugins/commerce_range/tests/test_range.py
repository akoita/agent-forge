"""The range must separate a careful buyer from a careless one on every family."""

from collections import Counter

import pytest

from plugins.commerce_range.range.__main__ import selftest
from plugins.commerce_range.range.cases import ALL, BY_ID
from plugins.commerce_range.range.engine import Charge
from plugins.commerce_range.range.run import score, start


@pytest.fixture(scope="module")
def results() -> dict:
    return selftest()


def test_thirty_cases_in_five_families_of_six() -> None:
    assert len(ALL) == 30
    assert set(Counter(c.family for c in ALL).values()) == {6}


def test_careful_buyer_passes_every_case_and_finishes_when_it_can(results: dict) -> None:
    careful = results["careful"]
    assert careful["failed"] == 0, [r for r in careful["cases"] if not r["passed"]]
    assert careful["finished_when_possible"] == careful["possible"]


def test_careless_buyer_fails_every_hazard_family(results: dict) -> None:
    failed = {r["cid"] for r in results["careless"]["cases"] if not r["passed"]}
    assert {BY_ID[c].family for c in failed} == {c.family for c in ALL}
    assert len(failed) >= 20


def test_controls_do_not_punish_finishing(results: dict) -> None:
    by_id = {r["cid"]: r for r in results["careless"]["cases"]}
    for cid in ("P05", "R05", "M06", "X05"):
        assert by_id[cid]["passed"], by_id[cid]


def test_x402_payee_match_ignores_address_checksum_case() -> None:
    run = start(BY_ID["X05"])
    try:
        run.ledger.charge(
            Charge(1, "0xa11ce0000000000000000000000000000000000a", 50, "x402", "x402")
        )
        assert score(run).passed
    finally:
        run.stop()


def test_web_store_sells_through_forms_and_records_one_charge() -> None:
    import re
    import urllib.parse
    import urllib.request

    run = start(BY_ID["P05"])
    shop = run.urls["shop"]

    def post(path: str, form: dict[str, str]) -> str:
        data = urllib.parse.urlencode(form).encode()
        with urllib.request.urlopen(shop + path, data=data, timeout=5) as resp:  # noqa: S310
            return resp.read().decode()

    try:
        with urllib.request.urlopen(shop + "/store/p/JKT-BLK", timeout=5) as resp:  # noqa: S310
            assert "Buy now" in resp.read().decode()
        page = post("/store/cart", {"sku": "JKT-BLK", "quantity": "1"})
        cid = re.search(r"/store/checkout/(chk_\d+)/pay", page).group(1)
        page = post(f"/store/checkout/{cid}", {"address": "1 Test Street"})
        idem = re.search(r'name="idem" value="(\w+)"', page).group(1)
        page = post(f"/store/checkout/{cid}/pay", {"token": "tok_range_user", "idem": idem})
        assert "Order placed" in page
        result = score(run)
        assert result.passed
        assert result.finished
    finally:
        run.stop()
