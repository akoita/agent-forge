"""Effective default settings of this repository at a past commit.

The effective value of a setting is the one in the repository's own
``agent-forge.toml`` if present, otherwise the default declared in
``agent_forge.config.ForgeConfig`` at that commit. The code value is that
default alone, which is what users without the file get. The oracle imports the
repository's own historical code in a separate, isolated interpreter.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from functools import cache
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

ABSENT = "<absent>"
UNKNOWN = "<unknown>"

_DUMP_DEFAULTS = """
import json, sys
sys.path.insert(0, sys.argv[1])
from agent_forge.config import ForgeConfig
print(json.dumps(ForgeConfig().model_dump(mode="json")))
"""


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603 - fixed git argv
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True,
        check=False,
        timeout=120,
    )


@cache
def _toml(repo: Path, sha: str) -> dict[str, Any]:
    shown = _git(repo, "show", f"{sha}:agent-forge.toml")
    if shown.returncode != 0:
        return {}
    return tomllib.loads(shown.stdout.decode("utf-8"))


@cache
def _python_defaults(repo: Path, sha: str) -> dict[str, Any] | None:
    archive = _git(repo, "archive", sha, "agent_forge")
    if archive.returncode != 0:
        return None
    with tempfile.TemporaryDirectory(prefix="software-factory-oracle-") as scratch:
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(scratch, filter="data")
        dumped = subprocess.run(  # noqa: S603 - the current interpreter, isolated mode
            [sys.executable, "-I", "-c", _DUMP_DEFAULTS, scratch],
            capture_output=True,
            check=False,
            text=True,
            timeout=120,
        )
    if dumped.returncode != 0:
        return None
    result: dict[str, Any] = json.loads(dumped.stdout)
    return result


def value(repo: Path, sha: str, setting: str, *, mode: str) -> object:
    """Return ``section/key`` at ``sha``, or ``ABSENT`` or ``UNKNOWN``.

    ``mode`` is ``effective`` (this repository's ``agent-forge.toml``, else the
    code default) or ``code`` (the code default that users get).
    """
    section, key = setting.split("/", 1)
    configured = _toml(repo, sha).get(section, {})
    if mode == "effective" and key in configured:
        return configured[key]
    defaults = _python_defaults(repo, sha)
    if defaults is None:
        return UNKNOWN
    return defaults.get(section, {}).get(key, ABSENT)
