"""Sign-in files inside mounted tool folders (#905)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from agent_forge.sandbox.bwrap import _USER_TOOLCHAIN_SUBDIRS
from agent_forge.sandbox.host_cache_view import link_tool_folders
from agent_forge.sandbox.private_files import PRIVATE_FILES, private_files, private_files_in

if TYPE_CHECKING:
    from pathlib import Path


def _write(path: Path, text: str = "token") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.mark.parametrize("entry", PRIVATE_FILES)
def test_every_entry_lies_in_a_folder_that_sandboxes_show(entry: str) -> None:
    assert any(entry.startswith(f"{folder}/") for folder in _USER_TOOLCHAIN_SUBDIRS)


@pytest.mark.parametrize("entry", PRIVATE_FILES)
def test_every_entry_is_found(tmp_path: Path, entry: str) -> None:
    secret = _write(tmp_path / entry.replace("*", "v1"))
    assert private_files(tmp_path) == {secret.resolve()}


def test_only_files_of_the_shown_folders_are_listed(tmp_path: Path) -> None:
    secret = _write(tmp_path / ".cargo" / "credentials.toml")
    _write(tmp_path / ".stack" / "upload" / "credentials.json")
    assert private_files_in([str(tmp_path / ".cargo")], tmp_path) == [secret]


def test_a_linked_tool_folder_or_file_is_hidden_at_its_real_place(tmp_path: Path) -> None:
    home, real = tmp_path / "home", tmp_path / "disk" / "cargo"
    home.mkdir()
    secret = _write(real / "credentials.toml")
    (home / ".cargo").symlink_to(real)
    moved = _write(real / "saved" / "config")
    (real / "config.toml").symlink_to(moved)
    assert private_files_in([str(real)], home) == sorted([secret, moved])


def test_a_tool_folder_view_leaves_them_out(tmp_path: Path) -> None:
    host, sandbox = tmp_path / "host", tmp_path / "sandbox"
    _write(host / ".pyenv" / "versions" / "3.13.1" / "pip.conf")
    _write(host / ".pyenv" / "version", "3.13.1")
    assert ".pyenv" in link_tool_folders(sandbox, host)
    assert (sandbox / ".pyenv" / "version").read_text() == "3.13.1"
    assert not (sandbox / ".pyenv" / "versions" / "3.13.1" / "pip.conf").exists()
