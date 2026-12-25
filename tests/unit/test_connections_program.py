"""Connected command-line tools: what runs, what asks, how it runs (RFC 012)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from agent_forge.agent.approvals import CONNECTION_CHANGE_CATEGORY, ApprovalGate
from agent_forge.connections import ConnectionSetupError, ConnectionStore
from agent_forge.connections.service import check_allowed_changes, from_description

from .test_connections import _cli, _open, repo

if TYPE_CHECKING:
    from agent_forge.tools.base import ToolRegistry

__all__ = ["repo"]  # fixture

_SCRIPT = """\
import json, os, sys, time
if "hang" in sys.argv:
    time.sleep(60)
print(json.dumps({
    "args": sys.argv[1:],
    "stdin": sys.stdin.read(),
    "cwd": os.getcwd(),
    "token": os.environ.get("TRACKER_TOKEN"),
    "other": os.environ.get("ANTHROPIC_API_KEY"),
}))
sys.exit("it failed" if "fail" in sys.argv else 0)
"""


@pytest.fixture
def tracker(tmp_path: Path) -> Path:
    """A command-line tool that prints how it was started, as JSON."""
    program = tmp_path / "bin" / "tracker"
    program.parent.mkdir()
    program.write_text(f"#!{sys.executable}\n{_SCRIPT}", encoding="utf-8")
    program.chmod(0o755)
    return program


async def _attached(tracker: Path, repo: Path) -> ToolRegistry:
    store = ConnectionStore()
    store.save(
        from_description(
            "tracker",
            program=str(tracker),
            read_commands=["issue  list", "status"],
            auth="token",
            token_env="TRACKER_TOKEN",  # noqa: S106
        )
    )
    store.set_token("tracker", "tok-tracker")
    tools, session = await _open(repo)
    assert "not usable" not in session.note  # type: ignore[union-attr]
    return tools


async def _yes(_request: object) -> bool:
    return True


async def test_reads_run_freely_without_a_shell_in_an_empty_folder(
    tracker: Path,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-host")
    read = (await _attached(tracker, repo)).get("cli__tracker__read")
    assert not read.requires_approval
    assert "octo/app on github.com" in read.description

    args = ["issue", "list", "; echo $(id) | cat"]
    result = await read.execute({"args": args}, None)  # type: ignore[arg-type]
    seen = json.loads(result.output.split("\n")[1])
    assert seen["args"] == args
    assert (seen["token"], seen["other"]) == ("tok-tracker", None)
    assert list(Path(seen["cwd"]).iterdir()) == []

    for other in (["issue", "close", "7"], ["issue"], ["issue list"], ["-x", "issue", "list"], []):
        refused = await read.execute({"args": other}, None)  # type: ignore[arg-type]
        assert "not an accepted read" in str(refused.error)


@pytest.mark.parametrize("person", [True, False])
async def test_every_other_command_needs_a_yes(tracker: Path, repo: Path, person: bool) -> None:
    run = (await _attached(tracker, repo)).get("cli__tracker__run")
    call = {"args": ["issue", "create", "--title", "a b"], "stdin": "Line one\nLine two"}
    gate = ApprovalGate(mode="prompt", callback=_yes) if person else ApprovalGate(mode="auto")
    request, decision = await gate.evaluate("cli__tracker__run", call, tool=run)
    assert request is not None
    assert decision is not None
    assert request.category == CONNECTION_CHANGE_CATEGORY
    assert request.reason.endswith(str(tracker))
    assert decision.approved is person
    done = await run.execute(call, None)  # type: ignore[arg-type]
    assert json.loads(done.output.split("\n")[1])["stdin"] == "Line one\nLine two"


async def test_failures_are_reported(
    tracker: Path,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = (await _attached(tracker, repo)).get("cli__tracker__run")
    failed = await run.execute({"args": ["fail"]}, None)  # type: ignore[arg-type]
    assert failed.exit_code == 1
    assert "it failed" in str(failed.error)
    for bad in ({"args": "issue list"}, {"args": ["a\0b"]}, {}):
        assert "list of text" in str((await run.execute(bad, None)).error)  # type: ignore[arg-type]
    monkeypatch.setattr("agent_forge.connections.program.TIMEOUT_SECONDS", 0.5)
    slow = await run.execute({"args": ["hang"]}, None)  # type: ignore[arg-type]
    assert "did not finish" in str(slow.error)
    tracker.unlink()
    _, session = await _open(repo)
    assert "not usable when this conversation started: tracker" in session.note  # type: ignore[union-attr]


def test_the_cli_connects_one_and_changes_its_reads(tracker: Path, repo: Path) -> None:
    add = ("add", "tracker", "--program", str(tracker), "--repo", str(repo))
    assert _cli(*add, text="n\n").exit_code == 1
    assert ConnectionStore().load() == {}
    result = _cli(*add, text="y\nissue list, pr view\n")
    assert result.exit_code == 0, result.output
    assert str(tracker) in result.output
    assert "every other command" in result.output
    _cli("review", "tracker", "--read", "status")
    assert ConnectionStore().get("tracker").service.read_commands == ["status"]
    with pytest.raises(ConnectionSetupError, match="only its reads run"):
        check_allowed_changes(["tracker:run"])
    missing = _cli("add", "x", "--program", "no-such-tool-here", "--yes")
    assert "no program called" in missing.output


async def test_a_program_inside_a_project_opened_since_is_not_started(
    tracker: Path, repo: Path
) -> None:
    from agent_forge import host_programs

    read = (await _attached(tracker, repo)).get("cli__tracker__read")
    host_programs.sandbox_can_write(tracker.parent.parent)

    result = await read.execute({"args": ["issue", "list"]}, None)  # type: ignore[arg-type]

    assert "found only inside the project" in str(result.error)
