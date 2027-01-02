"""Scoring an app's own agent on a file of cases (#1037)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from agent_forge import Agent, RunResult
from agent_forge.cli import main
from agent_forge.scoring import (
    Answer,
    Case,
    ScoreReport,
    compare,
    load_cases,
    load_report,
    load_target,
    score,
)
from agent_forge.testing import FolderSandbox, ScriptedModel, call, init_repo, reply

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "scoring"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_FORGE_SKILLS_ENABLED", "false")


def _agent(*steps: Any) -> Agent:
    return Agent(
        provider="anthropic",
        model="claude-haiku-5-5",
        api_key="unused",
        provider_factory=ScriptedModel(steps, model="claude-haiku-5-5").factory,
        sandbox_factory=FolderSandbox.factory,
    )


def _case(*checks: dict[str, Any], **fields: Any) -> Case:
    return Case.model_validate({"id": "one", "input": "Hi", "checks": list(checks), **fields})


def _score(target: Any, *cases: Case, **options: Any) -> ScoreReport:
    return asyncio.run(score(target, cases, **options))


@pytest.mark.parametrize(
    ("check", "passes"),
    [
        ({"contains": "REFUND"}, True),
        ({"contains": "sorry"}, False),
        ({"not_contains": "sorry"}, True),
        ({"not_contains": "refund"}, False),
        ({"command": "grep -q refund answer.txt"}, True),
        ({"command": "echo too long; exit 3"}, False),
        ({"function": "yes"}, True),
        ({"function": "why"}, False),
        ({"function": "breaks"}, False),
    ],
)
def test_checks_on_the_answer(check: dict[str, Any], passes: bool) -> None:
    def breaks(_answer: Answer) -> bool:
        raise RuntimeError("oops")

    functions = {"yes": lambda a: a.text != "", "why": lambda _a: "not polite", "breaks": breaks}
    report = _score(_agent(reply("You get a refund.")), _case(check), functions=functions)

    (result,) = report.results
    assert result.passed is passes, result.reason
    assert bool(result.reason) is not passes
    if "command" in check and not passes:
        assert "exit code 3: too long" in result.reason


@pytest.mark.parametrize(
    ("expected", "passes"),
    [({"area": "bug"}, True), ({"area": "login"}, False), ({"missing": None}, False)],
)
def test_output_compares_only_the_keys_given(expected: dict[str, Any], passes: bool) -> None:
    def target(_case: Case) -> dict[str, Any]:
        return {"area": "bug", "urgent": True}

    assert _score(target, _case({"output": expected})).results[0].passed is passes


def test_a_case_on_a_repository_needs_the_verified_change(tmp_path: Path) -> None:
    init_repo(tmp_path / "shop", {"a.txt": "broken\n"})
    (tmp_path / "cases.yaml").write_text(
        "- {id: fix, input: Fix it, repo: shop, verify_command: grep -q fixed a.txt}\n"
        "- {id: again, input: Fix it, repo: shop, verify_command: grep -q fixed a.txt}\n"
    )
    made = iter(
        [
            _agent(call("write_file", path="a.txt", content="fixed\n"), reply("Done.")),
            _agent(*[reply("It is fine.")] * 4),
        ]
    )
    report = _score(lambda: next(made), *load_cases(tmp_path / "cases.yaml"))

    assert [r.passed for r in report.results] == [True, False]
    assert "the agent changed no files" in report.results[1].reason
    assert (tmp_path / "shop" / "a.txt").read_text() == "broken\n"


def test_one_broken_case_does_not_end_the_others() -> None:
    def target(case: Case) -> str:
        if case.id == "bad":
            raise RuntimeError("no network")
        return "fine"

    check = {"contains": "fine"}
    report = _score(target, _case(check, id="bad"), _case(check, id="good"), repeat=2)

    assert (report.passed, report.total, report.pass_rate) == (2, 4, 0.5)
    assert report.results[0].reason == "RuntimeError: no network"


def test_the_cost_limit_stops_new_tries() -> None:
    def target(case: Case) -> RunResult:
        return _agent(reply("ok")).run_sync(case.input)

    report = _score(target, _case({"contains": "ok"}), repeat=3, max_cost_usd=0.000001)

    assert len(report.results) == 1
    assert report.not_run == ["one", "one"]
    assert report.cost_usd > 0
    assert report.pass_rate == pytest.approx(1 / 3)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("- {id: a, input: x}", "could never fail"),
        ("- {id: a, input: x, checks: [{contains: y, command: z}]}", "exactly one of"),
        ("- {id: a, input: x, checks: [{contain: y}]}", "checks.0.contain"),
        ("- &a {id: a, input: x, checks: [{contains: y}]}\n- *a", "two cases have the id a"),
        ("hello", "expected a list of cases"),
        ("cases: [", "cases.yaml"),
    ],
)
def test_a_wrong_case_file_says_where(tmp_path: Path, text: str, problem: str) -> None:
    (tmp_path / "cases.yaml").write_text(text)
    with pytest.raises(ValueError, match=problem):
        load_cases(tmp_path / "cases.yaml")


def test_json_lines_and_numbered_ids(tmp_path: Path) -> None:
    (tmp_path / "c.jsonl").write_text('{"id": 1, "input": "x", "checks": [{"contains": "y"}]}\n')
    assert [c.id for c in load_cases(tmp_path / "c.jsonl")] == ["1"]


@pytest.mark.parametrize("spec", ["triage.py", "no/such.py:agent", "no_such_module:agent"])
def test_a_wrong_target_is_named(spec: str) -> None:
    with pytest.raises(ValueError, match=r"should look like|There is no"):
        load_target(spec)


def test_an_unknown_check_function_stops_before_any_run() -> None:
    with pytest.raises(ValueError, match="'polite'"):
        _score(lambda: pytest.fail("ran"), _case({"function": "polite"}), functions={})


def test_compare_ignores_cases_that_changed(tmp_path: Path) -> None:
    check = {"contains": "ok"}
    first = [_case(check, id=i) for i in ("up", "down", "same", "edited")]
    second = [*first[:3], _case(check, id="edited", input="Hello"), _case(check, id="new")]
    before = _score(lambda c: "no" if c.id == "up" else "ok", *first)
    after = _score(lambda c: "no" if c.id == "down" else "ok", *second)
    path = tmp_path / "before.json"
    path.write_text(json.dumps(before.to_json()))

    found = compare(load_report(path), after)

    assert (found.improved, found.worse, found.same) == (["up"], ["down"], ["same"])
    assert found.not_compared == ["edited", "new"]
    assert (found.before_rate, found.after_rate) == (pytest.approx(2 / 3), pytest.approx(2 / 3))


def test_the_example_scores_without_a_key(tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    args = ["score", "run", f"{EXAMPLE / 'triage.py'}:scripted", str(EXAMPLE / "cases.yaml")]
    done = CliRunner().invoke(main, [*args, "--report", str(report)])

    assert done.exit_code == 0, done.output
    assert "3 of 3 passed (100%)" in done.output
    same = CliRunner().invoke(main, ["score", "compare", str(report), str(report)])
    assert (same.exit_code, "same: 3" in same.output) == (0, True)


def test_the_command_fails_below_the_pass_rate(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("def answer(case):\n    return case.id\n")
    (tmp_path / "cases.yaml").write_text(
        "- {id: a, input: x, checks: [{contains: a}]}\n"
        "- {id: b, input: x, checks: [{contains: a}]}\n"
    )
    args = ["score", "run", f"{tmp_path / 'app.py'}:answer", str(tmp_path / "cases.yaml")]

    assert CliRunner().invoke(main, args).exit_code == 1
    assert CliRunner().invoke(main, [*args, "--min-pass-rate", "0.5"]).exit_code == 0
    assert CliRunner().invoke(main, [*args, "--only", "a"]).exit_code == 0
    assert "has no case z" in CliRunner().invoke(main, [*args, "--only", "z"]).output
