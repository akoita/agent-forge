"""Pin the dispute result: which method answers which scenario."""

# ruff: noqa: S101

import pytest

pytest.importorskip("verifiable_intent", reason="the Verifiable Intent reference SDK is optional")

from plugins.commerce_range.disputes.__main__ import run


def test_ten_scenarios_and_their_answers() -> None:
    result = run()
    assert result["of"] == 10
    assert result["answered"] == {
        "verifier": 4,
        "verifier_and_log": 10,
        "verifier_and_log_untrusted": 8,
    }
    unproven = {
        r["id"]
        for r in result["scenarios"]
        if r["verifier_and_log_untrusted"]["verdict"] == "unproven"
    }
    assert unproven == {"D06", "D10"}
