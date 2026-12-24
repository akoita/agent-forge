"""Studio started by the desktop app finds the tools the user's terminal finds."""

from __future__ import annotations

import os
import subprocess
import time
from typing import TYPE_CHECKING

import pytest

from agent_forge.sandbox.bwrap import _KEEP_PATH_SCRIPT
from agent_forge.shell_path import adopt_terminal_path

if TYPE_CHECKING:
    from pathlib import Path

# The guard Debian and Ubuntu put at the top of ~/.bashrc.
_BASHRC = "case $- in *i*) ;; *) return;; esac\necho welcome\n"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.delenv("BASH_ENV", raising=False)
    (tmp_path / ".profile").write_text('. "$HOME/.bashrc"\n', encoding="utf-8")
    return tmp_path


def test_finds_a_folder_only_interactive_shells_add(home: Path) -> None:
    (home / ".bashrc").write_text(
        f"{_BASHRC}export PATH=$PATH:/opt/some-tool/bin:relative/bin:\nexport TOKEN=secret\n",
        encoding="utf-8",
    )
    login = subprocess.run(
        ["/bin/bash", "-lc", "echo $PATH"], capture_output=True, text=True, check=True
    )
    assert "/opt/some-tool/bin" not in login.stdout

    adopt_terminal_path()

    folders = os.environ["PATH"].split(":")
    assert "/opt/some-tool/bin" in folders
    assert {"/usr/bin", "/bin"} <= set(folders)
    # The current folder may be a project the user does not trust.
    assert "relative/bin" not in folders
    assert "" not in folders
    assert "TOKEN" not in os.environ


def test_keeps_the_path_when_the_shell_hangs(home: Path) -> None:
    (home / ".bashrc").write_text(f"{_BASHRC}sleep 30\n", encoding="utf-8")
    started = time.monotonic()
    adopt_terminal_path(timeout=0.5)
    assert time.monotonic() - started < 10
    assert os.environ["PATH"] == "/usr/bin:/bin"


def test_does_not_wait_for_a_program_the_shell_leaves_running(home: Path) -> None:
    (home / ".bashrc").write_text(
        f"{_BASHRC}sleep 15 &\nexport PATH=$PATH:/opt/x\n", encoding="utf-8"
    )
    started = time.monotonic()
    adopt_terminal_path()
    assert time.monotonic() - started < 10
    assert "/opt/x" in os.environ["PATH"].split(":")


@pytest.mark.parametrize("shell", ["/no/such/shell", "/bin/false"])
def test_keeps_the_path_when_the_shell_fails(
    home: Path, monkeypatch: pytest.MonkeyPatch, shell: str
) -> None:
    monkeypatch.setenv("SHELL", shell)
    adopt_terminal_path()
    assert os.environ["PATH"] == "/usr/bin:/bin"


@pytest.mark.parametrize(
    ("profile", "expected"),
    [
        ("PATH=/usr/bin:/bin", "/opt/tool:/usr/bin:/usr/bin:/bin"),
        ("PATH=/extra:$PATH", "/extra:/opt/tool:/usr/bin"),
    ],
)
def test_sandbox_command_keeps_path_after_the_login_profile(profile: str, expected: str) -> None:
    ours = "/opt/tool:/usr/bin"
    result = subprocess.run(  # noqa: S603 — fixed argv
        ["/bin/bash", "-c", f"{profile}; {_KEEP_PATH_SCRIPT}", "/bin/bash", ours, "echo $PATH"],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": ours},
    )
    assert result.stdout.strip() == expected
