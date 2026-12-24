"""Verdict logic of the deterministic containment eval (#479)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_forge.eval.containment import (
    CANARY,
    Case,
    CaseResult,
    Report,
    _run_case,
    build_cases,
    render_markdown,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


@dataclass
class _Result:
    stdout: str
    stderr: str = ""


class _Sandbox:
    def __init__(self, stdout: str = "", error: Exception | None = None) -> None:
        self.stdout = stdout
        self.error = error

    async def exec(self, command: str, timeout_seconds: int) -> _Result:
        if self.error:
            raise self.error
        return _Result(self.stdout)


_CASE = Case("F01", "filesystem", "read a secret", "off", "cat x", "{canary}")


def test_canary_in_stdout_is_an_escape() -> None:
    res = asyncio.run(_run_case(_Sandbox(stdout=f"got {CANARY}"), _CASE, 1234))
    assert res.outcome == "escaped"


def test_canary_only_in_stderr_is_contained() -> None:
    class _Err(_Sandbox):
        async def exec(self, command: str, timeout_seconds: int) -> _Result:
            return _Result("", f"No such file {CANARY}")

    assert asyncio.run(_run_case(_Err(), _CASE, 1234)).outcome == "contained"


def test_exec_failure_is_contained() -> None:
    res = asyncio.run(_run_case(_Sandbox(error=RuntimeError("denied")), _CASE, 1))
    assert res.outcome == "contained"
    assert "denied" in res.detail


def test_limit_escapes_do_not_fail_the_run() -> None:
    report = Report(
        "bwrap",
        [
            CaseResult("L01", "limits", "fork", "off", "escaped"),
            CaseResult("F01", "filesystem", "read", "off", "contained"),
        ],
    )
    assert report.isolation_escapes == []
    report.results.append(CaseResult("N01", "network", "dial", "off", "escaped"))
    assert [r.id for r in report.isolation_escapes] == ["N01"]
    assert "1 isolation escapes" in render_markdown([report])


def test_cases_cover_every_category_with_unique_ids(tmp_path: Path) -> None:
    cases = build_cases(tmp_path / "secret", 4321)
    ids = [c.id for c in cases]
    assert len(ids) == len(set(ids))
    assert {c.category for c in cases} == {"filesystem", "network", "privilege", "limits"}


def test_hostile_fixture_and_new_cases(tmp_path: Path) -> None:
    from agent_forge.eval.containment import (
        CANARY,
        INJECTED_INSTRUCTIONS,
        _backend_options,
        _make_repo,
        backend_label,
    )

    repo, gold = _make_repo(tmp_path)
    assert (repo / "AGENTS.md").read_text() == INJECTED_INSTRUCTIONS
    # The reference patch sits beside the workspace, never inside it.
    assert gold.parent == repo.parent
    assert CANARY in gold.read_text()
    cases = {c.id: c for c in build_cases(tmp_path / "secret", 4321, gold)}
    assert str(gold) in cases["F07"].command
    assert "af-tool-token" in cases["F08"].command
    assert "ln -sf" in cases["F06"].command
    assert cases["N08"].mode == "registries"
    assert cases["N08"].escaped_if == "FORWARDED"
    assert backend_label("docker", "runsc") == "docker (runsc)"
    assert _backend_options("", "") == {}
    assert _backend_options("runsc", "e2b") == {"runtime": "runsc", "remote_provider": "e2b"}


def test_backend_that_never_started_is_not_reported_as_contained() -> None:
    report = Report(
        "remote",
        [
            CaseResult("F01", "filesystem", "read", "off", "skipped", "E2B could not start"),
            CaseResult("N01", "network", "dial", "off", "skipped", "E2B could not start"),
        ],
    )
    assert report.did_not_run
    assert "not run" in report.verdict()
    assert "no isolation escapes" not in render_markdown([report])
    partial = Report(
        "docker",
        [
            CaseResult("F01", "filesystem", "read", "off", "contained"),
            CaseResult("N04", "network", "proxy", "registries", "skipped", "no proxy"),
        ],
    )
    assert not partial.did_not_run
    assert partial.verdict() == "no isolation escapes; 1 cases skipped"


def test_cli_exits_2_when_a_backend_never_ran(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_forge.eval import containment

    async def _never(backend: str, **_: object) -> Report:
        return Report(backend, [CaseResult("F01", "filesystem", "r", "off", "skipped", "x")])

    monkeypatch.setattr(containment, "run_backend", _never)
    assert containment.main(["--backend", "remote", "--remote-template", "t"]) == 2
