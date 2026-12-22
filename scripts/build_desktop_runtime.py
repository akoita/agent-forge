#!/usr/bin/env python3
"""Build the Agent Forge that the desktop installers ship (#242).

The result is a relocatable Python with Agent Forge and its Studio UI in it, for
the system this runs on::

    python scripts/build_desktop_runtime.py            # apps/desktop/build/runtime/
    python scripts/build_desktop_runtime.py --archive  # apps/desktop/build/runtime-*.tar.gz

The Windows installer ships the Linux archive, because Agent Forge runs in WSL
there. Needs ``uv`` and a built Studio UI (``npm run build`` in ``apps/studio``).
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "apps" / "desktop" / "build"
PYTHON = "3.13"


def _run(*args: str | Path) -> None:
    subprocess.run([str(arg) for arg in args], check=True)


def build(target: Path) -> None:
    """Put a standalone Python with Agent Forge installed at ``target``."""
    if not (ROOT / "apps" / "studio" / "dist" / "index.html").is_file():
        sys.exit("Build the Studio UI first: npm --prefix apps/studio run build")
    with tempfile.TemporaryDirectory() as tmp:
        pythons, wheels = Path(tmp, "python"), Path(tmp, "wheel")
        _run("uv", "python", "install", PYTHON, "--install-dir", pythons, "--no-bin")
        _run("uv", "build", "--wheel", "--out-dir", wheels, ROOT)
        source = next(path for path in pythons.glob("cpython-*") if not path.is_symlink())
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target, symlinks=True)
        python = target / "bin" / "python3"
        wheel = next(wheels.glob("*.whl"))
        # The packages come from uv.lock, checked against its hashes. "--frozen", because
        # a release bumps the version without it; the check below finds a missing package.
        locked = Path(tmp, "locked.txt")
        _run(
            *("uv", "export", "--quiet", "--frozen", "--project", ROOT, "--no-emit-project"),
            *("--no-dev", "--extra", "service", "--output-file", locked),
        )
        install = ("uv", "pip", "install", "--python", python, "--break-system-packages")
        _run(*install, "--require-hashes", "--requirement", locked)
        _run(*install, "--no-deps", wheel)
        _run("uv", "pip", "check", "--python", python)
        # The installed files are read-only, so Python cannot cache these itself.
        _run(python, "-m", "compileall", "-q", "--invalidation-mode", "unchecked-hash", target)
    # Away from the checkout, so this is the packaged Agent Forge.
    subprocess.run([python, "-I", "-m", "agent_forge.cli", "--version"], check=True, cwd="/")


def archive(source: Path) -> Path:
    """Pack ``source``, named after its version and content."""
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    packed = OUT / "runtime.tar.gz"
    with tarfile.open(packed, "w:gz") as tar:
        tar.add(source, arcname=".")
    with packed.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()[:12]
    for old in OUT.glob("runtime-*.tar.gz"):
        old.unlink()
    return packed.rename(OUT / f"runtime-{version}-{digest}.tar.gz")


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--archive", action="store_true", help="also pack it, for Windows")
    args = parser.parse_args()
    build(OUT / "runtime")
    print(archive(OUT / "runtime") if args.archive else OUT / "runtime")


if __name__ == "__main__":
    main()
