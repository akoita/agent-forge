"""Sign-in files inside the tool folders that a sandbox may read.

OS sandboxes show whole tool folders of the user's home, read-only, so agents
can run what is installed there. Some tools keep tokens, keys or passwords in
the same folder. :data:`PRIVATE_FILES` names them, and each sandbox hides the
ones that exist. The sandbox has its own home, so no tool in it reads its
settings from these places.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Iterable

#: Files and folders, relative to the home folder, that can hold a credential.
#: ``*`` stands for one folder name. A data table: when a new tool folder is
#: mounted, add the places where its tools save a sign-in.
PRIVATE_FILES: Final[tuple[str, ...]] = (
    ".cabal/config",
    ".cargo/config",
    ".cargo/config.toml",
    ".cargo/credentials",
    ".cargo/credentials.toml",
    ".deno/credentials.json",
    ".dotnet/corefx/cryptography",
    ".foundry/foundry.toml",
    ".foundry/keystores",
    ".nimble/github_api_token",
    ".opam/plugins/opam-publish",
    ".stack/config.yaml",
    ".stack/upload",
    # Settings that a tool keeps next to an installed version or environment.
    ".asdf/installs/*/*/etc/npmrc",
    ".asdf/installs/*/*/pip.conf",
    ".fnm/node-versions/*/installation/etc/npmrc",
    ".local/share/mise/installs/*/*/etc/npmrc",
    ".local/share/mise/installs/*/*/pip.conf",
    ".mise/installs/*/*/etc/npmrc",
    ".mise/installs/*/*/pip.conf",
    ".nvm/versions/node/*/etc/npmrc",
    ".pyenv/versions/*/pip.conf",
    ".volta/tools/image/node/*/etc/npmrc",
    "anaconda3/.condarc",
    "anaconda3/pip.conf",
    "mambaforge/.condarc",
    "mambaforge/pip.conf",
    "miniconda3/.condarc",
    "miniconda3/pip.conf",
)


def private_files(home: Path | None = None) -> frozenset[Path]:
    """The real paths of the entries of :data:`PRIVATE_FILES` that exist under *home*."""
    root = home or Path.home()
    found: set[Path] = set()
    for pattern in PRIVATE_FILES:
        for path in root.glob(pattern) if "*" in pattern else (root / pattern,):
            try:
                if path.exists():
                    found.add(path.resolve())
            except OSError:  # a folder this user cannot enter: the sandbox cannot either
                continue
    return frozenset(found)


def private_files_in(folders: Iterable[str], home: Path | None = None) -> list[Path]:
    """The private files that a sandbox showing *folders* must hide, in a stable order."""
    roots = [Path(folder) for folder in folders]
    return sorted(
        path for path in private_files(home) if any(path.is_relative_to(root) for root in roots)
    )


__all__ = ["PRIVATE_FILES", "private_files", "private_files_in"]
