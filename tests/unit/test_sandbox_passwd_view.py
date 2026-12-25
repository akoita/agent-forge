"""The sandbox user's home in the user database is the sandbox HOME (petstore run 3)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.passwd_view import passwd_with_home

if TYPE_CHECKING:
    import pytest

_USERS = "root:x:0:0:root:/root:/bin/bash\nkoita:x:1000:1000:Koita:/home/koita:/bin/bash\n"


def test_only_the_current_users_home_changes() -> None:
    out = passwd_with_home(_USERS, 1000, "/cache/home")
    assert out.splitlines() == [
        "root:x:0:0:root:/root:/bin/bash",
        "koita:x:1000:1000:Koita:/cache/home:/bin/bash",
    ]


def test_a_user_missing_from_the_file_gets_a_line() -> None:
    out = passwd_with_home(_USERS, 4242, "/tmp/home")
    assert out.splitlines()[:2] == _USERS.splitlines()
    fields = out.splitlines()[2].split(":")
    assert fields[2] == "4242" and fields[5] == "/tmp/home"


async def test_bwrap_mounts_the_copy_over_etc_passwd_and_removes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_forge.sandbox.bwrap import BwrapSandbox

    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda _cls: tmp_path / "home"))
    with (
        patch("agent_forge.sandbox.bwrap.platform.system", return_value="Linux"),
        patch("agent_forge.sandbox.bwrap.find_program", return_value="/usr/bin/bwrap"),
    ):
        sandbox = BwrapSandbox()
        await sandbox.start(str(repo), SandboxConfig(backend="bwrap", network_mode="off"))
        argv = sandbox._build_bwrap_argv("true", seccomp_fd=9)

    passwd = sandbox._passwd_path
    assert passwd is not None
    index = argv.index(passwd)
    assert argv[index - 1 : index + 2] == ["--ro-bind", passwd, "/etc/passwd"]
    # After the host's /etc, so the copy wins.
    assert argv.index("/etc") < index
    entry = next(
        line
        for line in Path(passwd).read_text().splitlines()
        if line.split(":")[2] == str(os.getuid())
    )
    assert entry.split(":")[5] == "/tmp/home"
    sandbox._cleanup_setup_cache()
    assert not Path(passwd).exists()
