"""Which processes of a container count as left by a command."""

from __future__ import annotations

from typing import Any

import pytest

from agent_forge.sandbox.docker import _IDLE_COMMAND, DockerSandbox

_IDLE = " ".join(_IDLE_COMMAND)
_INIT = ["100", "9", "Ss", f"/sbin/docker-init -- {_IDLE}"]
_LOOP = ["101", "100", "S", _IDLE]
_PAUSE = ["102", "101", "S", "/bin/sleep 3600"]


class _Container:
    def __init__(self, rows: list[list[str]]) -> None:
        self.rows = rows

    def top(self, **_: Any) -> dict[str, Any]:
        return {"Titles": ["PID", "PPID", "STAT", "COMMAND"], "Processes": self.rows}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "left"),
    [
        ([_INIT, _LOOP, _PAUSE], False),
        ([_INIT, _LOOP], False),
        ([["101", "9", "Ss", _IDLE], _PAUSE], False),
        ([_INIT, _LOOP, _PAUSE, ["110", "100", "Z", "[sh] <defunct>"]], False),
        ([_INIT, _LOOP, _PAUSE, ["110", "100", "S", "sleep 5"]], True),
        # Under another parent, the names of the idle loop count as a command.
        ([_INIT, _LOOP, ["110", "100", "S", "/bin/sleep 3600"]], True),
        ([_INIT, _LOOP, _PAUSE, ["110", "100", "S", _IDLE]], True),
        ([_INIT, _LOOP, _PAUSE, ["110", "9", "Ss", f"x -- {_IDLE}"]], True),
        # A stopped process can go on later, the loop itself included.
        ([_INIT, [*_LOOP[:2], "T", _IDLE], _PAUSE], True),
        ([_INIT, _LOOP, [*_PAUSE[:2], "t", "/bin/sleep 3600"]], True),
        ([_INIT, _LOOP, _PAUSE, ["110", "100", "T", "sleep 5"]], True),
        ([["unexpected"]], None),
    ],
)
async def test_what_counts_as_left(
    rows: list[list[str]], left: bool | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("docker.from_env", object)  # no Docker needed here
    sandbox = DockerSandbox()
    sandbox._container = _Container(rows)  # type: ignore[assignment]
    assert await sandbox.commands_left() is left
