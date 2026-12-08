#!/usr/bin/env python3
"""Keep the README a short visitor page.

    python3 scripts/check_readme.py [README] [--max-lines N]

Exits 1 when the README is longer than the limit. Step-by-step guides belong
in docs/getting-started.md and docs/features/, linked from the README.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

MAX_LINES = 150


def count_lines(path: Path) -> int:
    """Return the number of lines in ``path``."""
    return len(path.read_text(encoding="utf-8").splitlines())


def check(path: Path, max_lines: int = MAX_LINES) -> str | None:
    """Return an error message when ``path`` exceeds ``max_lines``, else ``None``."""
    lines = count_lines(path)
    if lines <= max_lines:
        return None
    return (
        f"{path} has {lines} lines; keep it under {max_lines}. "
        "Move how-to steps to docs/getting-started.md or docs/features/ and link to them."
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("readme", nargs="?", default="README.md", type=Path)
    parser.add_argument("--max-lines", type=int, default=MAX_LINES)
    args = parser.parse_args(argv)
    problem = check(args.readme, args.max_lines)
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        return 1
    print(f"{args.readme}: {count_lines(args.readme)} lines (limit {args.max_lines}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
