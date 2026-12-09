#!/usr/bin/env python3
"""Prepare and publish the release that goes with a closed GitHub milestone.

Subcommands::

    # On a branch: bump the version (pyproject, __init__, agent.json) and
    # turn [Unreleased] into a dated section.
    python scripts/milestone_release.py prepare 0.9.0

    # Print the CHANGELOG section of a version (used for the release notes).
    python scripts/milestone_release.py notes 0.9.0

    # In CI, after a milestone closes: check it, tag main and start release.yml.
    python scripts/milestone_release.py publish --milestone 23

``publish`` calls the ``gh`` CLI and needs ``GH_TOKEN`` and ``GITHUB_REPOSITORY``.
A milestone whose description contains ``release: none`` is closed without a
release.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PYPROJECT = _REPO_ROOT / "pyproject.toml"
_INIT = _REPO_ROOT / "agent_forge" / "__init__.py"
_CHANGELOG = _REPO_ROOT / "CHANGELOG.md"
_AGENT_JSON = _REPO_ROOT / "agent.json"
_CLOUD_DIR = _REPO_ROOT / "packages" / "agent-forge-cloud"
_CLOUD_PYPROJECT = _CLOUD_DIR / "pyproject.toml"
_CLOUD_INIT = _CLOUD_DIR / "agent_forge_cloud" / "__init__.py"

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
_PYPROJECT_VERSION_RE = re.compile(r'^(version\s*=\s*")([^"]+)(")', re.MULTILINE)
_INIT_VERSION_RE = re.compile(r'^(__version__\s*=\s*")([^"]+)(")', re.MULTILINE)
_MANIFEST_VERSION_RE = re.compile(r'^(\s*"version":\s*")([^"]+)(")', re.MULTILINE)
_MANIFEST_PIN_RE = re.compile(r'("agent-forge==)([^"]+)(")')
_UNRELEASED = "## [Unreleased]"
_SKIP_MARKER = re.compile(r"^\s*release:\s*none\s*$", re.IGNORECASE | re.MULTILINE)


class ReleaseError(Exception):
    """A release step cannot go ahead; the message says what to do."""


def _replace_version(text: str, pattern: re.Pattern[str], version: str, where: str) -> str:
    new_text, count = pattern.subn(rf"\g<1>{version}\g<3>", text, count=1)
    if count != 1:
        raise ReleaseError(f"No version line found in {where}")
    return new_text


def prepare(
    version: str,
    *,
    date: dt.date,
    pyproject: Path = _PYPROJECT,
    init: Path = _INIT,
    changelog: Path = _CHANGELOG,
    agent_json: Path = _AGENT_JSON,
    cloud_pyproject: Path = _CLOUD_PYPROJECT,
    cloud_init: Path = _CLOUD_INIT,
) -> None:
    """Bump the package version and date the CHANGELOG's [Unreleased] section.

    Args:
        version: The new version, ``X.Y.Z``.
        date: The release date written in the CHANGELOG heading.
        pyproject: Path to ``pyproject.toml``.
        init: Path to ``agent_forge/__init__.py``.
        changelog: Path to ``CHANGELOG.md``.
        agent_json: Path to the ACP registry manifest ``agent.json``.
        cloud_pyproject: The ``agent-forge-cloud`` package's ``pyproject.toml``; its
            version and its ``agent-forge==`` pin move with the core (ADR-048).
        cloud_init: ``agent_forge_cloud/__init__.py``.

    Raises:
        ReleaseError: When the version is malformed or a file lacks the expected line.
    """
    if not _SEMVER_RE.fullmatch(version):
        raise ReleaseError(f"Version must look like X.Y.Z, got '{version}'")
    log = changelog.read_text(encoding="utf-8")
    if f"## [{version}]" in log:
        raise ReleaseError(f"CHANGELOG.md already has a section for {version}")
    if _UNRELEASED not in log:
        raise ReleaseError("CHANGELOG.md has no '## [Unreleased]' section")
    log = log.replace(_UNRELEASED, f"{_UNRELEASED}\n\n## [{version}] - {date.isoformat()}", 1)
    pyproject.write_text(
        _replace_version(
            pyproject.read_text(encoding="utf-8"), _PYPROJECT_VERSION_RE, version, str(pyproject)
        ),
        encoding="utf-8",
    )
    init.write_text(
        _replace_version(init.read_text(encoding="utf-8"), _INIT_VERSION_RE, version, str(init)),
        encoding="utf-8",
    )
    manifest = agent_json.read_text(encoding="utf-8")
    manifest = _replace_version(manifest, _MANIFEST_VERSION_RE, version, str(agent_json))
    manifest = _replace_version(manifest, _MANIFEST_PIN_RE, version, str(agent_json))
    cloud = cloud_pyproject.read_text(encoding="utf-8")
    cloud = _replace_version(cloud, _PYPROJECT_VERSION_RE, version, str(cloud_pyproject))
    cloud = _replace_version(cloud, _MANIFEST_PIN_RE, version, str(cloud_pyproject))
    cloud_version = _replace_version(
        cloud_init.read_text(encoding="utf-8"), _INIT_VERSION_RE, version, str(cloud_init)
    )
    agent_json.write_text(manifest, encoding="utf-8")
    cloud_pyproject.write_text(cloud, encoding="utf-8")
    cloud_init.write_text(cloud_version, encoding="utf-8")
    changelog.write_text(log, encoding="utf-8")


def release_notes(version: str, changelog: Path = _CHANGELOG) -> str:
    """Return the body of the CHANGELOG section for *version*.

    Raises:
        ReleaseError: When CHANGELOG.md has no section for *version*.
    """
    lines = changelog.read_text(encoding="utf-8").splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith(f"## [{version}]")), None)
    if start is None:
        raise ReleaseError(f"CHANGELOG.md has no '## [{version}]' section")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## [")), len(lines))
    return "\n".join(lines[start + 1 : end]).strip() + "\n"


@dataclass(frozen=True)
class Plan:
    """What ``publish`` does for one closed milestone."""

    tag: str | None
    title: str
    reason: str


def plan_release(milestone: dict[str, object], version: str, existing_tags: set[str]) -> Plan:
    """Decide whether a closed milestone gets a release, and which tag.

    Args:
        milestone: The milestone object from the GitHub API.
        version: The package version on ``main``.
        existing_tags: Tags already in the repository.

    Returns:
        A plan with ``tag=None`` when the milestone is marked ``release: none``.

    Raises:
        ReleaseError: When the milestone still has open issues or the version
            on ``main`` was already released.
    """
    title = str(milestone.get("title", "")).strip()
    # Milestone titles start with their number, such as "23. Studio: ...".
    name = re.sub(r"^\d+\.\s*", "", title) or title
    if _SKIP_MARKER.search(str(milestone.get("description") or "")):
        return Plan(None, name, "milestone description says 'release: none'")
    open_issues = int(str(milestone.get("open_issues", 0)))
    if open_issues:
        raise ReleaseError(
            f"Milestone '{title}' still has {open_issues} open issue(s). "
            "Close or move them, then run this workflow again."
        )
    tag = f"v{version}"
    if tag in existing_tags:
        raise ReleaseError(
            f"Version {version} on main is already released as {tag}. Merge a release PR "
            "made with 'python scripts/milestone_release.py prepare <X.Y.Z>' first, then "
            "run the Milestone Release workflow again for this milestone."
        )
    return Plan(tag, f"{tag} — {name}", "ready")


def _gh(*args: str) -> str:
    result = subprocess.run(  # noqa: S603 - fixed gh argv, no shell
        ["gh", *args],  # noqa: S607 - gh is on PATH in GitHub Actions
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def publish(milestone_number: int, *, dry_run: bool = False) -> Plan:
    """Tag ``main`` for a closed milestone and start ``release.yml`` on the tag."""
    repo = os.environ["GITHUB_REPOSITORY"]
    sys.path.insert(0, str(_REPO_ROOT / "scripts"))
    from check_release import validate_release

    version = validate_release(_PYPROJECT, _INIT)
    milestone = json.loads(_gh("api", f"repos/{repo}/milestones/{milestone_number}"))
    if milestone.get("state") != "closed" and not dry_run:
        raise ReleaseError(f"Milestone {milestone_number} is not closed")
    tags = set(_gh("api", f"repos/{repo}/tags?per_page=100", "--jq", ".[].name").split())
    plan = plan_release(milestone, version, tags)
    if plan.tag is None or dry_run:
        return plan
    release_notes(version)  # fail before tagging if the CHANGELOG section is missing
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],  # noqa: S607 - git is on PATH in GitHub Actions
        check=True,
        capture_output=True,
        text=True,
        cwd=_REPO_ROOT,
    ).stdout.strip()
    tag_object = json.loads(
        _gh(
            "api",
            "-X",
            "POST",
            f"repos/{repo}/git/tags",
            "-f",
            f"tag={plan.tag}",
            "-f",
            f"message={plan.title}",
            "-f",
            f"object={sha}",
            "-f",
            "type=commit",
        )
    )
    _gh(
        "api",
        "-X",
        "POST",
        f"repos/{repo}/git/refs",
        "-f",
        f"ref=refs/tags/{plan.tag}",
        "-f",
        f"sha={tag_object['sha']}",
    )
    # A tag pushed with GITHUB_TOKEN starts no workflow, so dispatch release.yml on it.
    _gh(
        "workflow",
        "run",
        "release.yml",
        "--repo",
        repo,
        "--ref",
        plan.tag,
        "-f",
        f"title={plan.title}",
    )
    return plan


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_prepare = sub.add_parser("prepare", help="bump the version and date the CHANGELOG")
    p_prepare.add_argument("version")
    p_prepare.add_argument("--date", type=dt.date.fromisoformat, default=dt.date.today())
    p_notes = sub.add_parser("notes", help="print a version's CHANGELOG section")
    p_notes.add_argument("version")
    p_publish = sub.add_parser("publish", help="tag main for a closed milestone")
    p_publish.add_argument("--milestone", type=int, required=True)
    p_publish.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.command == "prepare":
            prepare(args.version, date=args.date)
            print(f"Prepared {args.version}. Edit the CHANGELOG section, then open a PR.")
        elif args.command == "notes":
            sys.stdout.write(release_notes(args.version))
        else:
            plan = publish(args.milestone, dry_run=args.dry_run)
            if plan.tag is None:
                print(f"No release: {plan.reason}.")
            else:
                verb = "Would tag" if args.dry_run else "Tagged"
                print(f"{verb} {plan.tag} and started release.yml: {plan.title}")
    except ReleaseError as exc:
        print(f"Milestone release failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
