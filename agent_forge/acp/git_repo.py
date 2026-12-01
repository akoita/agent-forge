"""Describe a folder's git repository for Studio: branch, sync state, and remote.

Everything here is pure parsing, so it is cheap to test. ``Workspace.git_status``
runs git and passes its output through these helpers. Remote URLs are cleaned
of credentials before they leave the bridge.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

_TRACK_RE = re.compile(r"\[(?P<info>[^\]]*)\]\s*$")
_AHEAD_RE = re.compile(r"ahead (\d+)")
_BEHIND_RE = re.compile(r"behind (\d+)")
# scp-like syntax: [user@]host:path, where host has no slash before the colon.
_SCP_RE = re.compile(r"^(?:[^@/]+@)?(?P<host>[^:/]+):(?P<path>.+)$")


@dataclass
class BranchHeader:
    """What ``git status --porcelain=v1 -b`` says about the branch."""

    branch: str = ""
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    upstream_gone: bool = False
    detached: bool = False
    unborn: bool = False


def parse_branch_header(line: str) -> BranchHeader:
    """Parse the ``## ...`` line of ``git status --porcelain=v1 -b``.

    Args:
        line: The header line, with or without its leading ``## ``.

    Returns:
        The branch, its upstream, and how far apart they are.
    """
    text = line.removeprefix("## ").strip()
    header = BranchHeader()
    for prefix in ("No commits yet on ", "Initial commit on "):
        if text.startswith(prefix):
            header.branch = text.removeprefix(prefix).split("...", 1)[0].strip()
            header.unborn = True
            return header
    if text.startswith("HEAD (no branch)"):
        header.detached = True
        return header
    track = _TRACK_RE.search(text)
    if track:
        info = track.group("info")
        text = text[: track.start()].strip()
        header.upstream_gone = info.strip() == "gone"
        if ahead := _AHEAD_RE.search(info):
            header.ahead = int(ahead.group(1))
        if behind := _BEHIND_RE.search(info):
            header.behind = int(behind.group(1))
    branch, _, upstream = text.partition("...")
    header.branch = branch.strip()
    header.upstream = upstream.strip()
    return header


@dataclass
class RemoteInfo:
    """A remote, described for display. ``url`` never carries credentials."""

    name: str
    url: str
    host: str = ""
    kind: str = "other"
    path: str = ""
    web_url: str = ""
    links: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """JSON shape sent to Studio."""
        return {
            "name": self.name,
            "url": self.url,
            "host": self.host,
            "kind": self.kind,
            "path": self.path,
            "web_url": self.web_url,
            "links": self.links,
        }


def _host_kind(host: str) -> str:
    lowered = host.lower()
    if lowered == "github.com" or lowered.startswith("github."):
        return "github"
    if "gitlab" in lowered:
        return "gitlab"
    if lowered == "bitbucket.org":
        return "bitbucket"
    return "other"


def describe_remote(name: str, raw_url: str) -> RemoteInfo:
    """Describe a remote URL: its host, the kind of host, and its web page.

    Args:
        name: The remote's name, such as ``origin``.
        raw_url: The URL from git config. It may hold credentials.

    Returns:
        The remote with credentials removed. ``kind`` is ``github``,
        ``gitlab``, ``bitbucket``, ``local`` or ``other``.
    """
    url = raw_url.strip()
    if "://" not in url:
        scp = _SCP_RE.match(url)
        # A Windows path such as C:\repo also matches; one letter is no host.
        if scp and len(scp.group("host")) > 1:
            host, path = scp.group("host"), scp.group("path")
            clean = f"{host}:{path}"
            return _finish(name, clean, host, path, f"https://{host}")
        return RemoteInfo(name=name, url=url, kind="local", path=url)
    parts = urlsplit(url)
    if parts.scheme == "file" or not parts.hostname:
        return RemoteInfo(name=name, url=url, kind="local", path=parts.path or url)
    host = parts.hostname
    netloc = host if parts.port is None else f"{host}:{parts.port}"
    clean = f"{parts.scheme}://{netloc}{parts.path}"
    web_netloc = netloc if parts.scheme in {"http", "https"} else host
    web_scheme = parts.scheme if parts.scheme in {"http", "https"} else "https"
    return _finish(name, clean, host, parts.path, f"{web_scheme}://{web_netloc}")


def _finish(name: str, clean: str, host: str, path: str, origin: str) -> RemoteInfo:
    path = path.strip("/").removesuffix(".git").strip("/")
    web_url = f"{origin}/{path}" if path else ""
    return RemoteInfo(
        name=name,
        url=clean,
        host=host,
        kind=_host_kind(host),
        path=path,
        web_url=web_url,
    )


# Per host kind: URL templates relative to the repository's web page.
# {ref} is the branch with "/" kept, {q} the branch fully escaped, {pr_q} a
# GitHub search query for the branch's pull requests, {sha} the commit.
_LINK_TEMPLATES: dict[str, dict[str, str]] = {
    "github": {
        "branch": "/tree/{ref}",
        "pulls": "/pulls?q={pr_q}",
        "new_pull": "/compare/{ref}?expand=1",
        "commit": "/commit/{sha}",
    },
    "gitlab": {
        "branch": "/-/tree/{ref}",
        "pulls": "/-/merge_requests?source_branch={q}",
        "new_pull": "/-/merge_requests/new?merge_request%5Bsource_branch%5D={q}",
        "commit": "/-/commit/{sha}",
    },
    "bitbucket": {
        "branch": "/src/{ref}",
        "pulls": "/pull-requests/",
        "new_pull": "/pull-requests/new?source={q}",
        "commit": "/commits/{sha}",
    },
}
_BRANCH_LINKS = ("branch", "pulls", "new_pull")


def remote_links(remote: RemoteInfo, *, branch: str, pushed: bool, commit: str) -> dict[str, str]:
    """Web links for the repository, the branch, its pull requests, and a commit.

    Args:
        remote: The remote, from :func:`describe_remote`.
        branch: The checked-out branch, or ``""`` when detached.
        pushed: Whether the branch exists on the remote.
        commit: The full hash of ``HEAD``, or ``""``.

    Returns:
        Links keyed ``repo``, ``branch``, ``pulls``, ``new_pull`` and
        ``commit``. Only links the host is known to serve are included.
    """
    base = remote.web_url
    if not base:
        return {}
    links = {"repo": base}
    values = {
        "ref": quote(branch, safe="/"),
        "q": quote(branch, safe=""),
        "pr_q": quote(f"is:pr head:{branch}", safe=":/"),
        "sha": commit,
    }
    for key, template in _LINK_TEMPLATES.get(remote.kind, {}).items():
        wanted = (branch and pushed) if key in _BRANCH_LINKS else bool(commit)
        if wanted:
            links[key] = base + template.format(**values)
    return links


def parse_remote_urls(config_output: str) -> dict[str, str]:
    """Map remote names to URLs from ``git config --get-regexp ^remote\\..*\\.url$``."""
    remotes: dict[str, str] = {}
    for line in config_output.splitlines():
        key, _, value = line.partition(" ")
        if not key.startswith("remote.") or not key.endswith(".url"):
            continue
        name = key.removeprefix("remote.").removesuffix(".url")
        remotes.setdefault(name, value.strip())
    return remotes


def pick_remote(remotes: dict[str, str], upstream: str) -> str:
    """Choose the remote to show: the upstream's, else ``origin``, else the first.

    Args:
        remotes: Remote names mapped to URLs.
        upstream: The upstream ref, such as ``origin/main``, or ``""``.

    Returns:
        A remote name, or ``""`` when the repository has no remotes.
    """
    if upstream:
        owners = [name for name in remotes if upstream.startswith(f"{name}/")]
        if owners:
            return max(owners, key=len)
    if "origin" in remotes:
        return "origin"
    return next(iter(remotes), "")
