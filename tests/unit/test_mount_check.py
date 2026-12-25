"""The sandbox's mount table is compared with the mounts that were asked for."""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING

import pytest

from agent_forge.sandbox.mount_check import (
    LaunchGate,
    MountLine,
    Requested,
    is_final,
    locate,
    parse_mountinfo,
    problem_in,
    requested_mounts,
)

if TYPE_CHECKING:
    from pathlib import Path

HOST = [
    MountLine("8:1", "/", "/"),
    MountLine("0:5", "/", "/dev"),
    MountLine("0:20", "/", "/dev/pts"),
    MountLine("8:2", "/", "/home"),
    MountLine("0:40", "/", "/home/me/repo/data"),
]
REQUESTED = Requested(
    binds=(
        ("/usr", "/usr"),
        ("/home/me/repo", "/workspace"),
        ("/home/me/repo/.git", "/workspace/.git"),
        ("/home/me/repo/.vscode", "/workspace/.vscode"),
    ),
    dev_mounts=("/dev",),
)
GOOD = [
    MountLine("0:90", "/newroot", "/"),
    MountLine("0:91", "/", "/proc"),
    MountLine("0:91", "/sys", "/proc/sys"),
    MountLine("0:92", "/", "/dev"),
    MountLine("0:5", "/null", "/dev/null"),
    MountLine("0:93", "/", "/dev/pts"),
    MountLine("8:1", "/usr", "/usr"),
    MountLine("8:2", "/me/repo", "/workspace"),
    MountLine("0:40", "/", "/workspace/data"),
    MountLine("8:2", "/me/repo/.git", "/workspace/.git"),
    MountLine("8:2", "/me/repo/.vscode", "/workspace/.vscode"),
]


def _check(table: list[MountLine]) -> str | None:
    return problem_in(table, HOST, REQUESTED, "/home/me/repo")


def _replaced(mount_point: str, line: MountLine) -> list[MountLine]:
    return [line if entry.mount_point == mount_point else entry for entry in GOOD]


def test_the_requested_table_passes() -> None:
    assert _check(GOOD) is None


def test_another_object_at_a_requested_place_is_refused() -> None:
    table = _replaced("/workspace/.vscode", MountLine("8:1", "/root", "/workspace/.vscode"))
    assert _check(table) == "unexpected mount at /workspace/.vscode"


def test_a_source_the_harness_made_is_not_followed_through_a_link(tmp_path: Path) -> None:
    made, elsewhere = tmp_path / "made", tmp_path / "elsewhere"
    elsewhere.mkdir()
    made.symlink_to(elsewhere)
    place = "/workspace/api/.git"
    host = [MountLine("8:1", "/", "/")]
    requested = Requested(((str(made), place),), ())
    table = [MountLine("0:90", "/newroot", "/"), MountLine("8:1", str(elsewhere), place)]
    assert problem_in(table, host, requested, "/home/me/repo") is None
    refused = problem_in(table, host, requested, "/home/me/repo", (str(made),))
    assert refused == f"unexpected mount at {place}"


def test_a_requested_object_at_another_place_is_refused() -> None:
    table = _replaced("/workspace/.vscode", MountLine("8:2", "/me/repo/.vscode", "/tmp/elsewhere"))
    assert _check(table) == "unexpected mount at /tmp/elsewhere"


def test_a_host_object_nobody_asked_for_is_refused() -> None:
    assert _check([*GOOD, MountLine("8:2", "/me/.ssh", "/workspace/kept")]) == (
        "unexpected mount at /workspace/kept"
    )


def test_a_missing_requested_mount_is_refused() -> None:
    table = [entry for entry in GOOD if entry.mount_point != "/workspace/.git"]
    assert _check(table) == "the mount at /workspace/.git is missing"


def test_a_host_device_under_another_name_is_refused() -> None:
    table = _replaced("/dev/null", MountLine("0:5", "/sda", "/dev/null"))
    assert _check(table) == "unexpected device at /dev/null"


def test_a_host_tmpfs_is_not_taken_for_a_new_one() -> None:
    # /home/me/repo/data is a host mount; it may only appear below its source.
    assert _check([*GOOD, MountLine("0:40", "/", "/tmp")]) == "unexpected mount at /tmp"


def test_the_console_must_be_a_terminal() -> None:
    assert _check([*GOOD, MountLine("0:20", "/3", "/dev/console")]) is None
    assert _check([*GOOD, MountLine("8:1", "/etc", "/dev/console")]) == (
        "unexpected device at /dev/console"
    )


def test_locate_uses_the_closest_and_latest_mount() -> None:
    assert locate("/home/me/repo/src", HOST) == ("8:2", "/me/repo/src")
    assert locate("/home/me/repo/data/x", HOST) == ("0:40", "/x")
    stacked = [*HOST, MountLine("9:9", "/sub", "/home")]
    assert locate("/home/me", stacked) == ("9:9", "/sub/me")
    assert locate("/x", []) is None


def test_mountinfo_lines_are_parsed_with_their_escapes() -> None:
    text = (
        "36 35 98:0 /mnt1 /mnt2 rw,noatime master:1 - ext3 /dev/root rw\n"
        "37 35 0:44 /a\\040b /with\\040space rw - tmpfs tmpfs rw\n"
        "broken\n"
    )
    assert parse_mountinfo(text) == [
        MountLine("98:0", "/mnt1", "/mnt2"),
        MountLine("0:44", "/a b", "/with space"),
    ]


def test_only_a_finished_root_is_final() -> None:
    assert is_final(GOOD)
    assert not is_final([MountLine("8:1", "/", "/"), MountLine("0:90", "/", "/tmp")])
    assert not is_final([*GOOD, MountLine("8:1", "/", "/")])


def test_mounts_are_read_from_the_command_line() -> None:
    argv = [
        "prlimit",
        "--as=1",
        "/usr/bin/bwrap",
        "--unshare-user",
        "--cap-drop",
        "ALL",
        "--dev",
        "/dev",
        "--ro-bind",
        "/usr",
        "/usr",
        "--setenv",
        "--bind",
        "x",
        "--bind",
        "/r",
        "/workspace",
        "--seccomp",
        "9",
        "--",
        "bash",
        "--bind",
        "/a",
        "/b",
    ]
    assert requested_mounts(argv, "/usr/bin/bwrap") == Requested(
        binds=(("/usr", "/usr"), ("/r", "/workspace")), dev_mounts=("/dev",)
    )


def test_an_option_that_cannot_be_checked_stops_the_launch() -> None:
    with pytest.raises(ValueError, match="--overlay"):
        requested_mounts(["bwrap", "--overlay", "/x", "--", "true"], "bwrap")


def test_the_gate_lets_bubblewrap_end_by_itself() -> None:
    async def run() -> str | None:
        gate = LaunchGate()
        gate.close_child_ends()  # bubblewrap ended before it wrote its process id
        return await gate.admit(["bwrap", "--", "true"], "bwrap", "/r")

    assert asyncio.run(run()) is None


def test_the_gate_kills_a_sandbox_it_cannot_check(monkeypatch: pytest.MonkeyPatch) -> None:
    killed: list[int] = []
    monkeypatch.setattr(os, "kill", lambda pid, _sig: killed.append(pid))

    async def run() -> str | None:
        gate = LaunchGate()
        os.write(gate.info_fd, b'{\n    "child-pid": 4194000\n}\n')
        gate.close_child_ends()
        monkeypatch.setattr(gate, "_final_table", _final)
        return await gate.admit(["bwrap", "--overlay", "/x", "--", "true"], "bwrap", "/r")

    async def _final(_pid: int) -> list[MountLine]:
        return GOOD

    assert asyncio.run(run()) == "cannot check the mounts of bubblewrap option --overlay"
    assert killed == [4194000]
