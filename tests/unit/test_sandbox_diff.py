"""Unit tests for the sandbox differential harness, with fake sandboxes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from agent_forge.eval import sandbox_diff as d


@dataclass
class _Result:
    exit_code: int
    stdout: str
    stderr: str = ""


class _FakeSandbox:
    """Runs nothing; answers each command with a fixed result."""

    extra = ""

    def __init__(self) -> None:
        self.repo = ""

    async def start(self, repo_path: str, _config: object) -> None:
        self.repo = repo_path

    async def exec(self, command: str, *, timeout_seconds: int) -> _Result:
        if "write" in command:
            Path(self.repo, "made.txt").write_text("x", encoding="utf-8")
        return _Result(0, f"ran {command}{self.extra} via http://tok@127.0.0.1:4242/")

    async def stop(self) -> None:
        return None

    def network_status(self) -> dict[str, object]:
        return {"mode": "off", "hosts": [], "requests": 0, "blocked": []}


class _PlantedSandbox(_FakeSandbox):
    extra = " planted"


class _BrokenSandbox(_FakeSandbox):
    async def start(self, repo_path: str, _config: object) -> None:
        raise RuntimeError("no launcher")


_PROBES = [d.Probe("T01", "echo", ("echo hi",)), d.Probe("T02", "write", ("write",))]


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()


@pytest.mark.asyncio
async def test_same_launcher_is_clean() -> None:
    report = await d.run_diff(("a", _FakeSandbox), ("b", _FakeSandbox), probes=_PROBES)
    assert report.clean
    assert report.probes == 2


@pytest.mark.asyncio
async def test_planted_difference_is_reported() -> None:
    report = await d.run_diff(("a", _FakeSandbox), ("b", _PlantedSandbox), probes=_PROBES)
    assert [diff.probe for diff in report.differences] == ["T01", "T02"]
    assert report.differences[0].fields == ["results"]
    assert "planted" in d.render_markdown(report)


@pytest.mark.asyncio
async def test_start_failure_is_an_error() -> None:
    report = await d.run_diff(("a", _FakeSandbox), ("b", _BrokenSandbox), probes=_PROBES[:1])
    assert not report.clean
    assert report.errors == ["T01 on b: start failed: no launcher"]


@pytest.mark.asyncio
async def test_host_writes_are_observed(tmp_path: Path) -> None:
    workdir = tmp_path / "root"
    workdir.mkdir()
    obs = await d.observe(_FakeSandbox, _PROBES[1], workdir, {})
    assert obs.host_changes == {"fixture/repo/made.txt": "file 644 2d711642b726b044"}


def test_normalise_hides_token_port_and_temp_names() -> None:
    text = "http://abc@127.0.0.1:5555/ /tmp/agent-forge-cache-k2j3h4 /tmp/af-diff-x1y2z3/p"
    assert d.normalise(text) == (
        "http://TOKEN@127.0.0.1:PORT/ /tmp/agent-forge-TMP /tmp/af-diff-TMP/p"
    )


def test_generated_probes_are_reproducible() -> None:
    assert d.generated_probes(5, 3) == d.generated_probes(5, 3)
    assert d.generated_probes(5, 3) != d.generated_probes(5, 4)
    assert [p.id for p in d.generated_probes(3, 1)] == ["G000", "G001", "G002"]


def test_containment_cases_become_probes(tmp_path: Path) -> None:
    probes = d.containment_probes(tmp_path / "secret", 1234, tmp_path / "gold.patch")
    ids = {p.id for p in probes}
    assert {"C-F01", "C-N01", "C-P01"} <= ids
    assert not any(p.id.startswith("C-L") for p in probes)


def test_snapshot_records_type_mode_and_content(tmp_path: Path) -> None:
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "f").write_text("a", encoding="utf-8")
    (tmp_path / "l").symlink_to("d/f")
    snap = d.snapshot(tmp_path)
    assert snap["l"] == "link d/f"
    assert snap["d"].startswith("dir ")
    assert snap["d/f"].startswith("file ")


def test_cli_rejects_unknown_launcher(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        d.main(["--left", "nope"])
    assert "unknown launcher" in capsys.readouterr().err


def test_cli_writes_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(d, "launchers", lambda: {"fake": _FakeSandbox})
    monkeypatch.setattr(d, "static_probes", lambda: _PROBES)
    code = d.main(
        ["--left", "fake", "--right", "fake", "--only", "T0", "--report-dir", str(tmp_path)]
    )
    assert code == 0
    assert "no differences in 2 probes" in (tmp_path / "sandbox-diff.md").read_text()
