"""Copy a folder without what makes git run programs in the repositories inside it.

A command can write every file of a conversation's own folder, also in a
repository it made there. Once such a folder lies in the user's project, the
user's git and editor read that repository's hooks and settings.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
from pathlib import Path
from typing import TYPE_CHECKING

from agent_forge import contained_files
from agent_forge.host_git import git_file_settings, loose_name, names_git_dir

if TYPE_CHECKING:
    from collections.abc import Callable

_MAX_SETTINGS_BYTES = 1024 * 1024
#: Left out: programs, and files that make git read its settings elsewhere.
_LEFT_OUT = frozenset({"hooks", "commondir", "config.worktree"})
_MAX_POINTER_BYTES = 16 * 1024
#: Settings that name neither a program nor another file to read.
_KEPT_SETTING = re.compile(
    r"^(core\.(repositoryformatversion|filemode|bare|symlinks|ignorecase|logallrefupdates"
    r"|precomposeunicode|autocrlf|eol)"
    r"|extensions\.(objectformat|refstorage|compatobjectformat)"
    r"|user\.(name|email)|init\.defaultbranch"
    r"|branch\..+\.(remote|merge|rebase)|remote\..+\.(url|fetch))$",
    re.DOTALL,
)


def _is_git_dir(names: list[str]) -> bool:
    found = {loose_name(name) for name in names}
    return "head" in found and bool(found & {"objects", "commondir"})


def _is_folder(path: Path) -> bool:
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except OSError:
        return False


def _quoted(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _plain_settings(config: bytes) -> bytes:
    """*config* with only the settings of :data:`_KEPT_SETTING`."""
    lines: list[str] = []
    for key, values in (git_file_settings(config) or {}).items():
        section, _, rest = key.partition(".")
        part, _, name = rest.rpartition(".")
        if not _KEPT_SETTING.match(key) or "\n" in part:
            continue
        head = section + (" " + _quoted(part) if part else "")
        lines.append(f"[{head}]\n" + "".join(f"\t{name} = {_quoted(v)}\n" for v in values))
    return "".join(lines).encode()


def _in_modules(here: Path, repository: Path) -> bool:
    """Whether *here* is where the repository folder *repository* keeps those of submodules."""
    if not here.is_relative_to(repository):
        return False
    rest = here.relative_to(repository).parts
    return bool(rest) and loose_name(rest[0]) == "modules"


def _plain_copy(source: Path, rel: Path, target: Path) -> None:
    """Write the settings file *rel* of *source* to *target* without what starts programs."""
    try:
        text = contained_files.read_file(source, str(rel), max_bytes=_MAX_SETTINGS_BYTES)
    except (OSError, ValueError):
        text = b""  # a link or an oversized file: git's defaults apply
    contained_files.write_file(target, str(rel), _plain_settings(text), mode=0o644)


def _leads_to(text: str, folder: Path, target: Path, names: set[str]) -> bool:
    """Whether *text*, read in *folder* of the copy *target*, names a repository in the copy.

    Each step must stay in the copy and be no link: a place on the way that
    lies elsewhere could lead somewhere else later.
    """
    if os.path.isabs(text) or os.path.splitdrive(text)[0]:
        return False
    at = list(folder.parts)
    for part in text.replace(os.sep, "/").split("/"):
        if part in ("", os.curdir):
            continue
        if part == os.pardir:
            if not at:
                return False
            at.pop()
            continue
        at.append(part)
        if at[0] not in names or not _is_folder(target.joinpath(*at)):
            return False
    return bool(at) and _is_git_dir(os.listdir(target.joinpath(*at)))


def _bring_pointer(source: Path, rel: Path, target: Path, names: set[str]) -> None:
    """Make the ``.git`` file or link *rel* again, when it leads to a repository in the copy."""
    try:
        if (source / rel).is_symlink():
            text = os.readlink(source / rel)
            if _leads_to(text, rel.parent, target, names):
                (target / rel).symlink_to(text)
            return
        data = contained_files.read_file(source, str(rel), max_bytes=_MAX_POINTER_BYTES)
        prefix, _, text = os.fsdecode(data).rstrip("\r\n").partition("gitdir: ")
        leads = not prefix and _leads_to(text, rel.parent, target, names)
    except (OSError, ValueError):
        return  # it cannot be read, so git could not follow it either
    if leads:
        contained_files.write_file(target, str(rel), data, mode=0o644)


def _remove(folder: Path, names: list[str]) -> None:
    for name in names:
        if _is_folder(folder / name):
            shutil.rmtree(folder / name, ignore_errors=True)
        else:
            (folder / name).unlink(missing_ok=True)


def copy_entries(source: Path, target: Path, refuse: Callable[[list[str]], None]) -> list[str]:
    """Copy what the folder *source* holds into the folder *target*. Links stay links.

    Each repository in the copy, *source* itself included, comes without its
    hooks and keeps only the settings that start no program. A ``.git`` file or
    link comes along only when it leads to a repository in the copy, because
    git reads the settings of any other place as they are there. None of these
    is in *target* at any moment before it was looked at.

    Args:
        source: The folder to copy from, without links in its path.
        target: The folder to copy into, without links in its path.
        refuse: Called with the names before anything is copied. It raises when
            one is taken: a name in *target* is never replaced.

    Returns:
        The names that are now in *target*.

    Raises:
        OSError: A file cannot be copied. What was copied is removed.
    """
    settings: list[Path] = []
    pointers: list[Path] = []
    repositories: list[Path] = []

    def _left_out(folder: str, names: list[str]) -> list[str]:
        here = Path(folder).relative_to(source)
        pointed = [n for n in names if names_git_dir(n) and not _is_folder(source / here / n)]
        pointers.extend(here / name for name in pointed)
        out = pointed
        if _is_git_dir(names):
            repositories.append(here)
            settings.extend(here / name for name in names if loose_name(name) == "config")
            out = out + [n for n in names if loose_name(n) in {*_LEFT_OUT, "config"}]
        # The repositories of submodules: a link there would lead git elsewhere too.
        for name in names:
            stored = any(_in_modules(here / name, repository) for repository in repositories)
            if stored and (source / here / name).is_symlink():
                out = [*out, name]
        return out

    listed = sorted(os.listdir(source))
    later = set(_left_out(str(source), listed))
    brought = {path.name for path in (*pointers, *settings)}
    refuse([name for name in listed if name not in later or name in brought])
    names = [name for name in listed if name not in later]
    made: list[str] = []
    try:
        for name in names:
            made.append(name)
            if _is_folder(source / name):
                shutil.copytree(source / name, target / name, symlinks=True, ignore=_left_out)
            else:
                shutil.copy2(source / name, target / name, follow_symlinks=False)
        made += sorted(brought)
        for path in settings:
            _plain_copy(source, path, target)
        for path in sorted(pointers, key=lambda path: len(path.parts)):
            _bring_pointer(source, path, target, set(names))
    except (OSError, shutil.Error):
        _remove(target, made)
        raise
    return sorted(name for name in made if os.path.lexists(target / name))


__all__ = ["copy_entries"]
