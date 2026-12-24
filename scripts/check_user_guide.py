#!/usr/bin/env python3
"""Keep the user guide in step with the changes users can see.

    python3 scripts/check_user_guide.py [--base REF]

A branch that adds an entry under Added, Changed or Removed in CHANGELOG.md
must also change a page in docs/guide/. When the guide needs no change, say why
in a commit message of the branch:

    User-guide: none, only the Python SDK changes

Exits 1 when neither is there. A release, which adds a version heading to the
changelog, is not checked: its entries were checked when they were written.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

CHANGELOG = "CHANGELOG.md"
GUIDE_DIR = "docs/guide/"
CHECKED_SECTIONS = frozenset({"added", "changed", "removed"})

VERSION_HEADING = re.compile(r"^## \[(\d[^\]]*)\]")
SECTION_HEADING = re.compile(r"^### (.+?)\s*$")
OPT_OUT = re.compile(
    r"^User-guide:[ \t]*none\b[ \t]*[,:(-]?[ \t]*(\w.*)$", re.IGNORECASE | re.MULTILINE
)


def versions(changelog: str) -> set[str]:
    """Return the released versions that ``changelog`` has a heading for."""
    return {m.group(1) for line in changelog.splitlines() if (m := VERSION_HEADING.match(line))}


def visible_entries(changelog: str) -> list[str]:
    """Return the entries under Added, Changed and Removed, in order."""
    entries: list[str] = []
    section = ""
    for line in changelog.splitlines():
        if line.startswith("## "):
            section = ""
        elif match := SECTION_HEADING.match(line):
            section = match.group(1).lower()
        elif line.startswith("- ") and section in CHECKED_SECTIONS:
            entries.append(line)
    return entries


def check(before: str, after: str, changed_files: list[str], messages: str) -> list[str]:
    """Return the new changelog entries that the user guide does not follow.

    Args:
        before: The changelog on the base branch.
        after: The changelog on this branch.
        changed_files: Repository paths this branch changes.
        messages: The commit messages of this branch.
    """
    if versions(after) - versions(before):
        return []
    if any(path.startswith(GUIDE_DIR) for path in changed_files) or OPT_OUT.search(messages):
        return []
    known = set(visible_entries(before))
    return [entry for entry in visible_entries(after) if entry not in known]


def _git(*args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main", help="branch this one merges into")
    args = parser.parse_args(argv)
    try:
        start = _git("merge-base", args.base, "HEAD").strip()
        missing = check(
            _git("show", f"{start}:{CHANGELOG}"),
            _git("show", f"HEAD:{CHANGELOG}"),
            _git("diff", "--name-only", start, "HEAD").splitlines(),
            _git("log", "--format=%B", f"{start}..HEAD"),
        )
    except subprocess.CalledProcessError as exc:
        print(f"error: {exc.stderr.strip()}", file=sys.stderr)
        return 1
    if not missing:
        print("user guide check OK")
        return 0
    print(
        f"error: {CHANGELOG} has new entries, but no page in {GUIDE_DIR} changed:", file=sys.stderr
    )
    for entry in missing:
        print(f"  {entry[:100]}", file=sys.stderr)
    print(
        "Update the guide (docs/engineering/update-user-guide.md), or add this line to a "
        "commit message:\n  User-guide: none, <why users of Studio and the terminal need nothing>",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
